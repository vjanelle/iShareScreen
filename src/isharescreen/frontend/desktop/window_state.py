"""Local desktop window geometry, in GLFW screen coordinates."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass

import glfw

from ...tui.storage import _state_dir

log = logging.getLogger(__name__)
Rect = tuple[int, int, int, int]


def _monitors():
    for monitor in glfw.get_monitors() or ():
        area = glfw.get_monitor_workarea(monitor)
        if area and min(area[2:]) > 0:
            name = glfw.get_monitor_name(monitor)
            if isinstance(name, bytes):
                name = name.decode(errors="replace")
            yield monitor, str(name), tuple(area)


def _overlap(rect: Rect, area: Rect) -> int:
    x, y, w, h = rect
    left, top, width, height = area
    return (max(0, min(x + w, left + width) - max(x, left))
            * max(0, min(y + h, top + height) - max(y, top)))


def _rect(value) -> Rect:
    if (not isinstance(value, list) or len(value) != 4
            or any(type(n) is not int or abs(n) > 1000000 for n in value)
            or min(value[2:]) <= 0):
        raise ValueError("invalid saved rectangle")
    return tuple(value)


@dataclass(frozen=True)
class WindowState:
    monitor: str
    area: Rect
    normal: Rect
    maximized: bool
    client: Rect

    @classmethod
    def load(cls):
        try:
            data = json.loads((_state_dir() / "window.json").read_text(encoding="utf-8"))
            area = _rect(data["area"])
            normal = _rect(data["normal"])
            client = _rect(data["client"])
            if type(data["maximized"]) is not bool or not isinstance(data["monitor"], str):
                return None
            if not glfw.init():
                return None
            matches = [m for m in _monitors() if m[1] == data["monitor"]]
            if not matches:
                return None
            # Identical displays can have the same name. Prefer the old origin.
            monitor, name, current = min(
                matches, key=lambda m: abs(m[2][0] - area[0]) + abs(m[2][1] - area[1])
            )
            left, top, width, height = current
            x, y, w, h = normal
            if current != area or not _overlap(normal, area):
                # Keep enough room to reach the title bar after a monitor move.
                w, h = min(w, width), min(h, max(1, height - 32))
                x = left + max(0, min(x - area[0], width - w))
                y = top + max(min(32, height - h), min(y - area[1], height - h))
                normal = (x, y, w, h)
            if data["maximized"]:
                # Work area excludes the taskbar but includes the title bar.
                # Preserve the measured decoration cost when the area changes.
                cw = width - max(0, area[2] - client[2])
                ch = height - max(0, area[3] - client[3])
                if min(cw, ch) <= 0:
                    return None
                client = (left, top + height - ch, cw, ch)
            else:
                client = normal
            return cls(name, current, normal, data["maximized"], client), monitor
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError, KeyError, glfw.GLFWError) as exc:
            log.debug("Ignoring saved viewer geometry: %s", exc)
            return None

    def restore(self, window):
        x, y, w, h = self.normal
        glfw.set_window_pos(window, x, y)
        glfw.set_window_size(window, w, h)
        if self.maximized:
            glfw.maximize_window(window)

    @classmethod
    def capture(cls, window, previous):
        if glfw.get_window_attrib(window, glfw.ICONIFIED):
            return previous
        rect = (*glfw.get_window_pos(window), *glfw.get_window_size(window))
        maximized = bool(glfw.get_window_attrib(window, glfw.MAXIMIZED))
        if min(rect[2:]) <= 0 or (previous and (previous.client, previous.maximized) == (rect, maximized)):
            return previous
        match = max(_monitors(), key=lambda m: _overlap(rect, m[2]), default=None)
        if not match or not _overlap(rect, match[2]):
            return previous
        _, name, area = match
        normal = previous.normal if maximized and previous else rect
        if maximized and (not previous or not _overlap(normal, area)):
            left, top, w, h = area
            normal = (left + w // 10, top + h // 10, w * 4 // 5, h * 4 // 5)
        return cls(name, area, normal, maximized, rect)

    def save(self):
        path = _state_dir() / "window.json"
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(asdict(self)), encoding="utf-8")
            temporary.replace(path)
        except OSError as exc:
            log.debug("Could not save viewer geometry: %s", exc)
