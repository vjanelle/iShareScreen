"""Native Win32 menus for the Wisp viewer. All HWND work stays on the GLFW thread."""
import ctypes as c
import logging
from ctypes import wintypes as wt

from ...proxy.wisp.menus import MenuBar
from .windows_theme import Theme, OWNERDRAW, WM_DRAWITEM, WM_MEASUREITEM
from .windows_alerts import Alerts, WM_ALERT

log = logging.getLogger(__name__)
user = c.WinDLL("user32", use_last_error=True)
common = c.WinDLL("comctl32", use_last_error=True)
UINT_PTR = c.c_size_t
LRESULT = c.c_ssize_t
PROC = c.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, UINT_PTR, UINT_PTR)


def _api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.argtypes = args
    fn.restype = result
    return fn


_create = _api(user, "CreateMenu", wt.HMENU)
_popup = _api(user, "CreatePopupMenu", wt.HMENU)
_append = _api(user, "AppendMenuW", wt.BOOL, wt.HMENU, wt.UINT, UINT_PTR, wt.LPCWSTR)
_set = _api(user, "SetMenu", wt.BOOL, wt.HWND, wt.HMENU)
_destroy = _api(user, "DestroyMenu", wt.BOOL, wt.HMENU)
_redraw = _api(user, "DrawMenuBar", wt.BOOL, wt.HWND)
_bounds = _api(user, "GetWindowRect", wt.BOOL, wt.HWND, c.POINTER(wt.RECT))
_place = _api(user, "SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, c.c_int, c.c_int,
              c.c_int, c.c_int, wt.UINT)
_end = _api(user, "EndMenu", wt.BOOL)
_timer = _api(user, "SetTimer", UINT_PTR, wt.HWND, UINT_PTR, wt.UINT, c.c_void_p)
_kill = _api(user, "KillTimer", wt.BOOL, wt.HWND, UINT_PTR)
_subclass = _api(common, "SetWindowSubclass", wt.BOOL, wt.HWND, PROC, UINT_PTR, UINT_PTR)
_remove = _api(common, "RemoveWindowSubclass", wt.BOOL, wt.HWND, PROC, UINT_PTR)
_default = _api(common, "DefSubclassProc", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

WM_COMMAND, WM_INITMENUPOPUP = 0x111, 0x117
WM_DPICHANGED = 0x02E0
WM_ENTERMENULOOP, WM_EXITMENULOOP, WM_TIMER = 0x211, 0x212, 0x113
GRAY, CHECKED, POPUP, SEPARATOR = 1, 8, 16, 0x800
REFRESH = 1


def _label(item):
    # Preserve literal ampersands and keep the original title for the wire.
    label = " ".join(item.title.replace("\0", "").split()).replace("&", "&&")
    if item.key:
        mods = [name for bit, name in ((8, "⌃"), (4, "⌥"), (2, "⇧"), (1, "⌘"))
                if item.mods & bit]
        key = {" ": "Space", "\t": "Tab", "\r": "Enter", "\x1b": "Esc", "\b": "Backspace",
               "\uf700": "↑", "\uf701": "↓", "\uf702": "←", "\uf703": "→"}.get(
                   item.key, item.key.upper().replace("&", "&&"))
        label += "\t" + "".join(mods) + key
    return label


def _add(parent, flags, command, label):
    data = c.cast(label, wt.LPCWSTR) if flags & OWNERDRAW else label
    if not _append(parent, flags, command, data):
        raise c.WinError(c.get_last_error())


def _submenu(parent, label, flags=0):
    child = _popup()
    if not child:
        raise c.WinError(c.get_last_error())
    try:
        _add(parent, flags | POPUP, child, label)
    except OSError:
        _destroy(child)
        raise
    return child


class NativeMenu:
    def __init__(self, hwnd, session):
        self.hwnd = hwnd
        self.session = session
        self.handle = self.epoch = self.model = self.active = None
        self.commands = {}
        self.popups = {}
        self.timer = 0
        self.theme = None
        self.dpi_changed = False
        self.alerts = Alerts(hwnd) if session.notifications else None
        self.last_alert = None
        self.proc = PROC(self._dispatch)

    def __enter__(self):
        if not _subclass(self.hwnd, self.proc, 1, 0):
            raise c.WinError(c.get_last_error())
        return self

    def fit_to_monitor(self, area):
        # GLFW's frame estimate doesn't include our owner-drawn menu.
        rect = wt.RECT()
        if not _bounds(self.hwnd, c.byref(rect)):
            return
        x, y, width, height = area
        w, h = rect.right - rect.left, rect.bottom - rect.top
        if w <= width and h <= height:
            return
        w, h = min(width, w), min(height, h)
        left = max(x, min(rect.left, x + width - w))
        top = max(y, min(rect.top, y + height - h))
        _place(self.hwnd, None, left, top, w, h, 0x14)  # NOZORDER | NOACTIVATE

    def __exit__(self, *exc):
        if self.alerts:
            self.alerts.close()
        if self.timer:
            _kill(self.hwnd, self.timer)
        _remove(self.hwnd, self.proc, 1)
        if self.handle and _set(self.hwnd, None):
            _destroy(self.handle)
        if self.theme:
            self.theme.close()

    def _dispatch(self, hwnd, msg, wparam, lparam, *_):
        try:
            if msg == WM_DPICHANGED:
                # Rebuild after Windows has applied the destination monitor DPI.
                self.dpi_changed = True
            if self.theme and msg in (WM_MEASUREITEM, WM_DRAWITEM) and not wparam and lparam:
                if self.theme.handle(msg, lparam):
                    return 1
            epoch, _, frame, _ = self.session.view
            live = epoch == self.epoch and frame is not None
            if msg == WM_ALERT and self.alerts and live:
                self.alerts.click(lparam)
                return 0
            # Windows runs its own modal loop while a menu is open. Let the
            # viewer repaint and clear private content promptly on lock.
            if msg == WM_ENTERMENULOOP and live:
                self.timer = _timer(hwnd, 0x5753, 100, None)
            elif msg == WM_EXITMENULOOP and self.timer:
                _kill(hwnd, self.timer)
                self.timer = 0
            elif msg == WM_TIMER and self.timer and wparam == self.timer:
                if not live:
                    _end()
                return 0
            if live and msg == WM_INITMENUPOPUP and wparam in self.popups:
                # Refresh asynchronously. Never block the native menu loop on TCP.
                self.session.submit(epoch, 18, self.popups[wparam])
            if live and msg == WM_COMMAND and not lparam:
                if wparam == REFRESH:
                    self.session.submit(epoch, 18, 0xffff)
                    return 0
                if wparam in self.commands:
                    self.session.submit(epoch, 19, self.commands[wparam])
                    return 0
        except Exception:
            log.exception("Wisp menu event failed")
        return _default(hwnd, msg, wparam, lparam)

    def sync(self, epoch, active, color=None):
        if self.alerts:
            if epoch != self.epoch or not active:
                self.alerts.close()
            event = self.session.alert
            if active and event and event != self.last_alert and event[0] == epoch:
                self.last_alert = event
                if not self.alerts.show():
                    log.warning("Windows could not display the Messages alert")
        model = self.session.menus if active else MenuBar()
        color = color or (self.theme.color if self.theme else None)
        if (not self.dpi_changed and epoch == self.epoch and active == self.active and model == self.model
                and color == (self.theme.color if self.theme else None)):
            self.model = model
            return
        menu = _create()
        if not menu:
            raise c.WinError(c.get_last_error())
        commands, popups = {}, {}
        old_theme = self.theme
        if color:
            self.theme = Theme(self.hwnd, color)
            self.theme.style(menu)

        def label(text, top=False):
            return self.theme.label(text, top) if self.theme else text

        style = OWNERDRAW if self.theme else 0

        def fill(parent, nodes, path):
            for item in nodes:
                if item.separator:
                    _add(parent, SEPARATOR, 0, None)
                    continue
                step = path + (item.identity,)
                flags = style | (0 if item.enabled else GRAY) | (CHECKED if item.mark else 0)
                if item.children is not None:
                    sub = _submenu(parent, label(_label(item), not path), flags)
                    if self.theme:
                        self.theme.style(sub)
                    if not path:
                        popups[sub] = item.index
                    if item.children:
                        fill(sub, item.children, step)
                    else:
                        _add(sub, GRAY | style, 0, label("No items available"))
                else:
                    command = 100 + len(commands)
                    if command >= 0xf000:
                        raise ValueError("Too many Wisp menu commands")
                    commands[command] = step
                    _add(parent, flags, command, label(_label(item)))

        try:
            if model.roots:
                fill(menu, model.roots, ())
            else:
                sub = _submenu(menu, label("Wisp", True), style)
                if self.theme:
                    self.theme.style(sub)
                if model.unavailable:
                    _add(sub, GRAY | style, 0, label("Mac menus unavailable"))
                _add(sub, style if active else GRAY | style, REFRESH, label("Refresh Mac menus"))
            if self.theme and (not old_theme or old_theme.color != color):
                self.theme.apply()
            if not _set(self.hwnd, menu):
                raise c.WinError(c.get_last_error())
        except Exception:
            _destroy(menu)
            if self.theme:
                self.theme.close()
            self.theme = old_theme
            raise
        if self.handle:
            _destroy(self.handle)
        if old_theme:
            old_theme.close()
        self.handle, self.epoch, self.model = menu, epoch, model
        self.commands, self.popups = commands, popups
        self.active = active
        self.dpi_changed = False
        _redraw(self.hwnd)
