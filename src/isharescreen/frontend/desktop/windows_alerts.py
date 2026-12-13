"""Windows notification-area integration for a connected Messages viewer."""
import ctypes as c
from ctypes import wintypes as w

user = c.WinDLL("user32")
shell = c.WinDLL("shell32")
WM_ALERT = 0x8000 + 17
NIN_BALLOONUSERCLICK = 0x405
WM_LBUTTONUP = 0x202
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 1, 2, 4, 16


class _Data(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("hwnd", w.HWND), ("id", w.UINT), ("flags", w.UINT),
        ("callback", w.UINT), ("icon", w.HICON), ("tip", w.WCHAR * 128),
        ("state", w.DWORD), ("mask", w.DWORD), ("info", w.WCHAR * 256),
        ("timeout", w.UINT), ("title", w.WCHAR * 64), ("info_flags", w.DWORD),
        ("guid", c.c_byte * 16), ("balloon_icon", w.HICON),
    ]


user.SendMessageW.restype = c.c_ssize_t
user.LoadIconW.restype = w.HICON


class Alerts:
    def __init__(self, hwnd):
        self.hwnd = w.HWND(hwnd)
        self.data = _Data(c.sizeof(_Data), hwnd, 1, 0, WM_ALERT)
        self.data.tip = "Messages"
        self.added = False

    def close(self):
        if self.added:
            shell.Shell_NotifyIconW(NIM_DELETE, c.byref(self.data))
            self.added = False

    def show(self):
        if not self.added:
            self.data.flags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            self.data.icon = (user.SendMessageW(self.hwnd, 0x7F, 1, 0)
                              or user.LoadIconW(None, 32512))
            self.added = bool(shell.Shell_NotifyIconW(NIM_ADD, c.byref(self.data)))
        if not self.added:
            return False
        self.data.flags = NIF_INFO
        self.data.info = "New message"
        self.data.title = "Messages"
        # The shell can reject a small window icon as a custom balloon icon.
        # Keep it in the tray and use the system information glyph for alerts.
        self.data.info_flags = 0x81  # NIIF_INFO | NIIF_RESPECT_QUIET_TIME
        if not shell.Shell_NotifyIconW(NIM_MODIFY, c.byref(self.data)):
            self.close()
            return False
        return True

    def click(self, event):
        if self.added and event in (NIN_BALLOONUSERCLICK, WM_LBUTTONUP):
            if user.IsIconic(self.hwnd):
                user.ShowWindow(self.hwnd, 9)
            user.SetForegroundWindow(self.hwnd)
