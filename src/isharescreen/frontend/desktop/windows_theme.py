"""Per-window DWM caption colors and owner-drawn Win32 menu items."""
import ctypes as c
from ctypes import wintypes as w

user = c.WinDLL("user32")
gdi = c.WinDLL("gdi32")
dwm = c.WinDLL("dwmapi")
WM_DRAWITEM, WM_MEASUREITEM = 0x2B, 0x2C
OWNERDRAW = 0x100


class MenuInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("mask", w.DWORD), ("style", w.DWORD),
                ("max_height", w.UINT), ("background", w.HBRUSH),
                ("help_id", w.DWORD), ("data", c.c_size_t)]


class Measure(c.Structure):
    _fields_ = [("type", w.UINT), ("id", w.UINT), ("item", w.UINT),
                ("width", w.UINT), ("height", w.UINT), ("data", c.c_size_t)]


class Draw(c.Structure):
    _fields_ = [("type", w.UINT), ("id", w.UINT), ("item", w.UINT),
                ("action", w.UINT), ("state", w.UINT), ("hwnd", w.HWND),
                ("dc", w.HDC), ("rect", w.RECT), ("data", c.c_size_t)]


def rgb(color):
    r, g, b = color
    return r | g << 8 | b << 16


gdi.CreateSolidBrush.restype = w.HBRUSH
gdi.CreateFontW.restype = w.HFONT
gdi.SelectObject.restype = w.HGDIOBJ
user.GetDC.restype = w.HDC


class Theme:
    def __init__(self, hwnd, color):
        self.hwnd = w.HWND(hwnd)
        self.color = color
        self.dark = sum(color) < 384
        self.background = w.HBRUSH(gdi.CreateSolidBrush(rgb(color)))
        self.highlight = w.HBRUSH(gdi.CreateSolidBrush(0x644E3A if self.dark else 0xF8E5D4))
        self.foreground = 0xF5F5F5 if self.dark else 0x181818
        self.labels = {}
        dpi = user.GetDpiForWindow(self.hwnd)
        self.px = max(1, round(8*dpi/96))
        self.font = w.HFONT(gdi.CreateFontW(-round(13*dpi/96), 0, 0, 0, 400, 0, 0, 0,
                                            1, 0, 0, 5, 0, "Segoe UI"))

    def apply(self):
        # Windows 10 supports immersive dark mode, 11 also accepts exact colors.
        for attr, value in ((20, self.dark), (35, rgb(self.color)), (36, self.foreground)):
            dwm.DwmSetWindowAttribute(self.hwnd, attr, c.byref(w.DWORD(value)), 4)

    def close(self):
        for obj in (self.font, self.background, self.highlight):
            gdi.DeleteObject(obj)

    def style(self, menu):
        info = MenuInfo(c.sizeof(MenuInfo), 2, 0, 0, self.background)
        user.SetMenuInfo(w.HMENU(menu), c.byref(info))

    def label(self, text, top):
        index = len(self.labels) + 1
        self.labels[index] = (text.replace("&&", "&"), top)
        return index

    def handle(self, msg, ptr):
        item = (Measure if msg == WM_MEASUREITEM else Draw).from_address(ptr)
        if item.type != 1 or item.data not in self.labels:
            return False
        label, top = self.labels[item.data]
        title, _, key = label.partition("\t")
        measure = msg == WM_MEASUREITEM
        dc = w.HDC(user.GetDC(self.hwnd) if measure else item.dc)
        old = w.HGDIOBJ(gdi.SelectObject(dc, self.font))
        try:
            if measure:
                rect = w.RECT()
                user.DrawTextW(dc, label, -1, c.byref(rect), 0xC20)  # CALCRECT, SINGLELINE, NOPREFIX
                item.width = rect.right + self.px * (1 if top else 9)
                item.height = (3 if top else 4) * self.px
            else:
                saved = gdi.SaveDC(dc)
                try:
                    rect = item.rect
                    selected = item.state & (1 | 0x40)
                    user.FillRect(dc, c.byref(rect), self.highlight if selected else self.background)
                    gdi.SetBkMode(dc, 1)
                    gdi.SetTextColor(dc, 0x929292 if item.state & 6 else self.foreground)
                    flags = 0x824  # SINGLELINE, VCENTER, NOPREFIX
                    if not top:
                        rect.left += self.px
                        if item.state & 8:
                            user.DrawTextW(dc, "✓", -1, c.byref(rect), flags)
                        rect.left += 2*self.px
                        rect.right -= 3*self.px
                    user.DrawTextW(dc, title, -1, c.byref(rect), flags | int(top))
                    if key:
                        user.DrawTextW(dc, key, -1, c.byref(rect), flags | 2)
                finally:
                    gdi.RestoreDC(dc, saved)
        finally:
            gdi.SelectObject(dc, old)
            if measure:
                user.ReleaseDC(self.hwnd, dc)
        return True
