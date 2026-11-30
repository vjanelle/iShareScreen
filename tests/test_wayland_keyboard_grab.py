import glfw

from isharescreen.frontend.desktop import keyboard_grab


class WaylandConnection:
    def __init__(self, display):
        self.requests = []

    def inhibit(self, surface):
        self.requests.append(("inhibit", surface))
        return 123

    def release(self, inhibitor):
        self.requests.append(("release", inhibitor))


def test_wayland_focus_capture_lifecycle(monkeypatch):
    from isharescreen.frontend.desktop import wayland_grab

    connection = WaylandConnection(10)
    monkeypatch.setattr(wayland_grab, "_Connection", lambda display: connection)
    monkeypatch.setattr(glfw, "get_wayland_display", lambda: 10, raising=False)
    monkeypatch.setattr(glfw, "get_wayland_window", lambda window: 20, raising=False)
    grab = wayland_grab.WaylandGrab(object())
    # Creating an unfocused viewer must not inhibit desktop shortcuts.
    assert connection.requests == []
    assert grab.enable()
    assert grab.enable()
    grab.disable()
    grab.disable()
    assert grab.enable()
    grab.disable()
    assert connection.requests == [
        ("inhibit", 20), ("release", 123),
        ("inhibit", 20), ("release", 123),
    ]


def test_factory_uses_wayland_backend(monkeypatch):
    from isharescreen.frontend.desktop import wayland_grab

    monkeypatch.setattr(keyboard_grab.sys, "platform", "linux")
    monkeypatch.setattr(glfw, "get_x11_display", lambda: None, raising=False)
    monkeypatch.setattr(glfw, "get_wayland_display", lambda: 10, raising=False)
    connection = WaylandConnection(10)
    monkeypatch.setattr(wayland_grab, "_Connection", lambda display: connection)
    monkeypatch.setattr(glfw, "get_wayland_window", lambda window: 20, raising=False)
    grab = keyboard_grab.make_grab(object())
    assert grab.enable()
    grab.disable()
    assert connection.requests == [("inhibit", 20), ("release", 123)]


def test_missing_wayland_protocol_falls_back_without_crashing(monkeypatch):
    from isharescreen.frontend.desktop import wayland_grab

    monkeypatch.setattr(keyboard_grab.sys, "platform", "linux")
    monkeypatch.setattr(glfw, "get_x11_display", lambda: None, raising=False)
    monkeypatch.setattr(glfw, "get_wayland_display", lambda: 10, raising=False)
    monkeypatch.setattr(glfw, "get_wayland_window", lambda window: 20, raising=False)

    def unavailable(display):
        raise RuntimeError("compositor does not support shortcut inhibition")

    monkeypatch.setattr(wayland_grab, "_Connection", unavailable)
    grab = keyboard_grab.make_grab(object())
    assert grab.enable() is False
    grab.disable()
