import sys
from unittest.mock import Mock

import numpy as np
import pytest

from isharescreen.frontend.desktop.wisp_chrome import Decoration, toolbar_color, window_icon
from isharescreen.proxy.media.tiles import TileFrame
from isharescreen.proxy.wisp.protocol import Parser, message, string
from isharescreen.proxy.wisp.session import Session


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows menu")
def test_move_to_smaller_monitor(monkeypatch):
    from isharescreen.frontend.desktop import windows_menu as menus

    menu = menus.NativeMenu(1, Session("mac", "a.b", (1920, 1080, 1)))
    rect = menus.wt.RECT(-1240, 150, 360, 1150)

    def bounds(hwnd, out):
        menus.c.memmove(out, menus.c.byref(rect), menus.c.sizeof(rect))
        return True

    place = Mock()
    monkeypatch.setattr(menus, "_bounds", bounds)
    monkeypatch.setattr(menus, "_place", place)
    menu.fit_to_monitor((-1920, 0, 1920, 1040))
    place.assert_not_called()
    menu.fit_to_monitor((-1280, 0, 1280, 680))
    place.assert_called_once_with(1, None, -1280, 0, 1280, 680, 0x14)


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows menu")
def test_menu_remeasures_once_after_dpi_change(monkeypatch):
    from isharescreen.frontend.desktop import windows_menu as menus

    for name in ("_create", "_popup", "_append", "_set", "_destroy", "_redraw", "_default"):
        monkeypatch.setattr(menus, name, Mock(return_value=1))
    theme = Mock()
    color = (30, 30, 30)
    theme.return_value.color = color
    theme.return_value.label.return_value = 1
    monkeypatch.setattr(menus, "Theme", theme)
    menu = menus.NativeMenu(1, Session("mac", "a.b", (1920, 1080, 1)))
    menu.sync(1, True, color)
    menu._dispatch(1, menus.WM_DPICHANGED, 0, 0)
    menu.sync(1, True, color)
    menu.sync(1, True, color)
    assert theme.call_count == 2


def test_toolbar_sample_and_badge():
    decoration = Decoration((320, 200, 640, 400),
                            (44, 12, 14, 16, 16, 36, 14, 16, 16, 60, 14, 16, 16))
    y = np.full((400, 656), 32, np.uint8)
    y[20:68, 16:160] = 190
    y[16:80, 242:254] = 250
    uv = bytes([128]) * (328 * 200)
    frame = TileFrame(y.tobytes(), uv, uv, 640, 400, 656, 328, 320, 200)
    color = toolbar_color(frame, decoration)
    assert color == pytest.approx((33, 32, 33), abs=1)
    renderer = Mock()
    decoration.draw(renderer, 640, 400, False, color)
    img = renderer.set_cursor_image.call_args.args[0]
    x, y = renderer.set_cursor_pos.call_args.args[0]
    pixels = np.frombuffer(img.rgba, dtype=np.uint8).reshape(img.height, img.width, 4)
    assert tuple(pixels[44-y, 64-x]) == (*color, 255)
    assert tuple(pixels[44-y, 40-x]) == (255, 95, 87, 255)
    assert x <= 16 and y <= 20


def test_app_icon_is_scoped_and_decoded():
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage
    image = QImage(32, 32, QImage.Format.Format_RGBA8888)
    image.fill(0xff00ff00)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    png = bytes(buffer.data())
    session = Session("mac", "a.b", (640, 480, 1))
    for app in ("other", "a.b"):
        packet = message(103, string(app) + png)
        [(kind, data)] = Parser().feed(packet)
        session.control(None, kind, data, 0)
        if app == "other":
            assert session.icon is None
    w, h, pixels = window_icon(session.icon)
    assert (w, h) == (32, 32)
    assert tuple(pixels[0][0]) == (0, 255, 0, 255)
    assert window_icon(png[:16] + bytes.fromhex("ffffffff") + png[20:]) is None
    assert window_icon(b"bad") is None
