from unittest.mock import Mock

import numpy as np
import pytest

from isharescreen.frontend.desktop.wisp_chrome import Decoration, toolbar_color, window_icon
from isharescreen.proxy.media.tiles import TileFrame
from isharescreen.proxy.wisp.protocol import Parser, message, string
from isharescreen.proxy.wisp.session import Session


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
