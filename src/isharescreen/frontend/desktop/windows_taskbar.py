"""Windows Shell links and per-remote-app taskbar Jump Lists."""
import ctypes as c
import hashlib
from pathlib import Path
import subprocess
import sys
import uuid
from contextlib import ExitStack, contextmanager

from ...proxy.wisp.protocol import launch_args


def app_id(host, app):
    key = f"{host.lower()}\0{app}".encode()
    return "iShareScreen.Wisp." + hashlib.sha256(key).hexdigest()[:24]


def command(host, app, notifications, *, settings):
    args = launch_args(host, app, notifications=notifications)
    if settings:
        args.append("--settings")
    target = Path(sys.executable)
    if not getattr(sys, "frozen", False):
        windowed = target.with_name("pythonw.exe")
        if windowed.exists():
            target = windowed
        args = ["-m", "isharescreen.tui.entry", *args]
    return str(target), subprocess.list2cmdline(args)


def _guid(value):
    return (c.c_ubyte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)


def _check(hr):
    if hr < 0:
        raise OSError(f"Windows Shell HRESULT 0x{hr & 0xffffffff:08X}")


def _call(obj, slot, *args):
    # COM vtable slots include IUnknown. All arguments here are ctypes
    # pointers, wide strings, or explicitly sized Windows integers.
    table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
    types = [type(a) if isinstance(a, (c.c_int, c.c_wchar_p)) else c.c_void_p for a in args]
    method = c.WINFUNCTYPE(c.c_long, c.c_void_p, *types)(table[slot])
    _check(method(obj, *args))


@contextmanager
def _shell():
    ole = c.WinDLL("ole32")
    with ExitStack() as stack:
        _check(ole.CoInitializeEx(None, 2))  # COINIT_APARTMENTTHREADED
        stack.callback(ole.CoUninitialize)

        def create(clsid, iid):
            obj = c.c_void_p()
            _check(ole.CoCreateInstance(_guid(clsid), None, 1, _guid(iid), c.byref(obj)))
            stack.callback(_call, obj, 2)  # Release
            return obj

        yield stack, create


def _query(stack, obj, iid):
    interface = c.c_void_p()
    _call(obj, 0, _guid(iid), c.byref(interface))
    stack.callback(_call, interface, 2)
    return interface


class _StringVariant(c.Structure):
    # VT_LPWSTR borrows the Python string for IPropertyStore::SetValue.
    _fields_ = [("vt", c.c_ushort), ("reserved", c.c_ushort * 3),
                ("text", c.c_wchar_p), ("padding", c.c_void_p)]


def _link(stack, create, target, args, *, title=None, identity=None):
    link = create("00021401-0000-0000-C000-000000000046",   # IShellLinkW
                  "000214F9-0000-0000-C000-000000000046")
    _call(link, 20, c.c_wchar_p(target))  # SetPath
    _call(link, 11, c.c_wchar_p(args))    # SetArguments
    _call(link, 17, c.c_wchar_p(target), c.c_int(0))  # SetIconLocation
    props = _query(stack, link, "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")
    for guid, pid, text in (
        ("F29F85E0-4FF9-1068-AB91-08002B27B3D9", 2, title),  # PKEY_Title
        ("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3", 5, identity),  # AppUserModel_ID
    ):
        if text is not None:
            key = c.create_string_buffer(uuid.UUID(guid).bytes_le + pid.to_bytes(4, "little"))
            value = _StringVariant(vt=31, text=text)
            _call(props, 6, key, c.byref(value))
    _call(props, 7)  # Commit
    return link


def save_shortcut(path, host, app, notifications):
    with _shell() as (stack, create):
        link = _link(stack, create, *command(host, app, notifications, settings=False),
                     identity=app_id(host, app))
        persist = _query(stack, link, "0000010B-0000-0000-C000-000000000046")
        _call(persist, 6, c.c_wchar_p(str(path)), c.c_int(1))  # IPersistFile::Save


def register(host, app, notifications):
    identity = c.c_wchar_p(app_id(host, app))
    _check(c.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID(identity))
    with _shell() as (stack, create):
        link = _link(stack, create, *command(host, app, notifications, settings=True),
                     title="Settings")
        tasks = create("2D3468C1-36A7-43B6-AC24-D3F02FD9607A",  # IObjectCollection
                       "5632B1A4-E38A-400A-928A-D4CD63230295")
        _call(tasks, 5, link)  # AddObject
        dest = create("77F10CF0-3DB5-4966-B520-B7C54FD35ED6",  # ICustomDestinationList
                      "6332DEBF-87B5-4670-90C0-5E57B408A49E")
        _call(dest, 3, identity)  # SetAppID
        removed = c.c_void_p()
        _call(dest, 4, c.byref(c.c_uint()), _guid("92CA9DCD-5622-4BBA-A805-5E9F541BD8C9"),
              c.byref(removed))  # BeginList, IID_IObjectArray
        stack.callback(_call, removed, 2)
        try:
            _call(dest, 7, tasks)  # AddUserTasks
            _call(dest, 8)  # CommitList
        except OSError:
            _call(dest, 11)  # AbortList
            raise
