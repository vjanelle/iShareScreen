"""Local controls over the host-provided traffic light rectangles."""
from dataclasses import dataclass
from typing import NamedTuple

import numpy as np


def window_icon(png):
    # Wisp appIcon is a small PNG. Bound dimensions before allocating a decoder.
    if not png or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        return None
    size = int.from_bytes(png[16:20], "big")
    if not 1 <= size <= 128 or size != int.from_bytes(png[20:24], "big"):
        return None
    from PySide6.QtGui import QImage
    image = QImage.fromData(png, "PNG").convertToFormat(QImage.Format.Format_RGBA8888)
    if image.isNull() or image.width() != size or image.height() != size:
        return None
    pixels = np.frombuffer(image.constBits(), np.uint8).reshape(size, size, 4)
    return size, size, pixels.tolist()


def toolbar_color(frame, decoration):
    """Sample away from the sharing badge, matching the renderer's YUV matrix."""
    buttons = list(decoration.buttons())
    if buttons:
        _, x, y, w, h = buttons[-1]
        width, height = decoration.geometry[:2]
        xs = np.linspace(x+w+18, x+w+68, 13) / width
        ys = (y + h/2 + np.arange(-4, 5, 2)) / height
    else:
        xs = np.linspace(.15, .85, 21)
        ys = np.linspace(.01, .04, 5)
    if frame.v is None or frame.bit_depth != 8:
        return None

    def sample(plane, stride, width, height):
        rows = np.frombuffer(plane, np.uint8, count=stride * height).reshape(height, stride)
        values = rows[np.ix_((ys * height).astype(int).clip(0, height-1),
                             (xs * width).astype(int).clip(0, width-1))]
        return float(np.median(values))

    y = sample(frame.y, frame.y_stride, frame.width, frame.height)
    u, v = (sample(p, frame.uv_stride, frame.chroma_width, frame.chroma_height) - 127.5
            for p in (frame.u, frame.v))
    rgb = (y + 1.5748*v, y - .187324*u - .468124*v, y + 1.8556*u)
    return tuple(max(0, min(255, round(n))) for n in rgb)


class _Overlay(NamedTuple):
    width: int
    height: int
    rgba: bytes
    hotspot_x: int = 0
    hotspot_y: int = 0


@dataclass(frozen=True)
class Decoration:
    geometry: tuple | None
    chrome: tuple | None

    def buttons(self):
        if not self.geometry or not self.chrome or not self.chrome[0]:
            return
        width, height = self.geometry[:2]
        for i, action in enumerate(("close", "minimize", "zoom")):
            x, y, w, h = self.chrome[1 + 4*i:5 + 4*i]
            if (0 < w <= 48 and 0 < h <= 48 and x + w <= width
                    and y + h <= height and y < self.chrome[0]):
                yield action, x, y, w, h

    def button(self, pos):
        if pos is None or not self.geometry:
            return None
        # Undo Wisp's rounded 16-bit normalization at rectangle boundaries.
        x, y = (round(p * n / 65535) for p, n in zip(pos, self.geometry))
        for action, left, top, w, h in self.buttons():
            if left <= x < left + w and top <= y < top + h:
                return action
        return None

    def draw(self, renderer, width, height, hover, color=None):
        # Wisp uses the OS pointer, so its single RGBA overlay is available
        # for the buttons even when macOS covers them with a sharing badge.
        buttons = list(self.buttons())
        if not buttons:
            renderer.set_cursor_image(None)
            return
        sx, sy = width / self.geometry[0], height / self.geometry[1]
        x0 = max(0, int((min(x for _, x, y, w, h in buttons) - 10) * sx))
        y0 = max(0, int((min(y for _, x, y, w, h in buttons) - 6) * sy))
        cols = min(width, round((max(x+w for _, x, y, w, h in buttons) + 10) * sx)) - x0
        rows = min(height, round((max(y+h for _, x, y, w, h in buttons) + 8) * sy)) - y0
        if not (0 < cols <= 1024 and 0 < rows <= 256):
            renderer.set_cursor_image(None)
            return
        rgba = np.zeros((rows, cols, 4), dtype=np.uint8)
        if color:
            rgba[:] = (*color, 255)
        yy, xx = np.ogrid[:rows, :cols]
        colors = {"close": (255, 95, 87), "minimize": (255, 189, 46), "zoom": (40, 200, 64)}
        for action, x, y, w, h in buttons:
            dx = xx + x0 + .5 - (x + w/2) * sx
            dy = yy + y0 + .5 - (y + h/2) * sy
            radius = min(w*sx, h*sy) / 2
            alpha = np.clip(radius + .5 - np.hypot(dx, dy), 0, 1)
            inside = alpha > 0
            if color:
                rgba[inside, :3] = np.rint(color + alpha[inside, None] *
                                          (np.array(colors[action]) - color))
            else:
                rgba[inside, :3] = colors[action]
                rgba[inside, 3] = alpha[inside] * 255
            if hover:
                length, stroke = radius * .53, max(.65, radius * .1)
                if action == "close":
                    mark = abs(abs(dx) - abs(dy)) < stroke * 1.4
                elif action == "minimize":
                    mark = abs(dy) < stroke
                else:
                    mark = (abs(dy) < stroke) | (abs(dx) < stroke)
                rgba[mark & (abs(dx) <= length) & (abs(dy) <= length), :3] = (48, 39, 34)
        renderer.set_cursor_image(_Overlay(cols, rows, rgba.tobytes()))
        renderer.set_cursor_pos((x0, y0))
