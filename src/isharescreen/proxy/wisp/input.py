"""US physical GLFW keys to macOS virtual keycodes, without character callbacks."""
import glfw

from .protocol import pack

# macOS virtual keycode order puts Y (16) before T (17).
CODES = {ord(k): v for k, v in zip(
    "ASDFHGZXCVBQWERYT123465=97-80]OU[IPLJ'K;\\,/NM.`",
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17,
     *range(18, 36), *range(37, 48), 50], strict=True)}
CODES.update({
    glfw.KEY_ENTER: 36, glfw.KEY_TAB: 48, glfw.KEY_SPACE: 49, glfw.KEY_BACKSPACE: 51,
    glfw.KEY_ESCAPE: 53, glfw.KEY_LEFT_SUPER: 55, glfw.KEY_RIGHT_SUPER: 54,
    glfw.KEY_LEFT_SHIFT: 56, glfw.KEY_RIGHT_SHIFT: 60, glfw.KEY_CAPS_LOCK: 57,
    glfw.KEY_LEFT_ALT: 58, glfw.KEY_RIGHT_ALT: 61,
    glfw.KEY_LEFT_CONTROL: 55, glfw.KEY_RIGHT_CONTROL: 54,
    glfw.KEY_LEFT: 123, glfw.KEY_RIGHT: 124, glfw.KEY_DOWN: 125, glfw.KEY_UP: 126,
    glfw.KEY_HOME: 115, glfw.KEY_END: 119, glfw.KEY_DELETE: 117,
    glfw.KEY_PAGE_UP: 116, glfw.KEY_PAGE_DOWN: 121, glfw.KEY_KP_ENTER: 76,
})
CODES.update({glfw.KEY_F1 + i: code for i, code in enumerate(
    (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111))})


class Keyboard:
    def __init__(self):
        self.held = {}

    def event(self, key, action, mods):
        if key not in CODES:
            return
        if action == glfw.RELEASE:
            if key not in self.held:
                return
            del self.held[key]
        else:
            if action == glfw.REPEAT and key not in self.held:
                return
            self.held[key] = CODES[key]
        flags = 0
        if mods & glfw.MOD_SHIFT:
            flags |= 1 << 17
        if mods & glfw.MOD_ALT:
            flags |= 1 << 19
        if mods & (glfw.MOD_CONTROL | glfw.MOD_SUPER):
            flags |= 1 << 20
        return CODES[key], int(action != glfw.RELEASE), flags

    def release(self):
        events = [(code, 0, 0) for code in reversed(self.held.values())]
        self.held.clear()
        return events


def rectangle(width, height, cw, ch):
    ratio = min(width / cw, height / ch)
    w, h = min(width, cw * ratio), min(height, ch * ratio)
    return (width - w) / 2, (height - h) / 2, w, h


def point(x, y, width, height, cw, ch):
    left, top, w, h = rectangle(width, height, cw, ch)
    if left <= x < left + w and top <= y < top + h:
        return round((x - left) * 65535 / w), round((y - top) * 65535 / h)


class Controls:
    def __init__(self, send):
        self.send = send
        self.keys = Keyboard()
        self.buttons = {}
        self.last = None

    def key(self, key, action, mods):
        event = self.keys.event(key, action, mods)
        if event:
            self.send(6, pack("HBI", *event))

    def move(self, pos):
        if pos is None:
            return
        if self.buttons:
            button = next(reversed(self.buttons))
            self.buttons[button] = self.buttons[button][0], pos
            self.send(2, pack("BHH", button, *pos))
        else:
            self.send(1, pack("HH", *pos))

    def button(self, button, down, pos, now):
        if down and pos is not None:
            count = 1
            if self.last:
                prev, when, xy, clicks = self.last
                if prev == button and now - when < .45 and max(abs(a-b) for a, b in zip(xy, pos)) < 300:
                    count = min(clicks + 1, 3)
            self.last = button, now, pos, count
            self.buttons[button] = count, pos
            self.send(3, pack("BBHH", button, count, *pos))
        elif not down and button in self.buttons:
            count, saved = self.buttons.pop(button)
            self.send(4, pack("BBHH", button, count, *(pos or saved)))

    def scroll(self, dx, dy, pos):
        if pos is not None:
            values = [max(-32768, min(32767, round(v * 16))) for v in (dx, dy)]
            self.send(5, pack("hhBBBHH", *values, 0, 0, 1, *pos))

    def release(self):
        for event in self.keys.release():
            self.send(6, pack("HBI", *event))
        for button in list(self.buttons):
            self.button(button, False, None, 0)
