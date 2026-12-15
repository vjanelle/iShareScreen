from unittest.mock import Mock

import glfw

from isharescreen.proxy.wisp.input import point, Keyboard


def test_character_callback_ignores_text(monkeypatch):
    from isharescreen.frontend.desktop import wisp

    callbacks = Mock()
    monkeypatch.setattr(wisp, "glfw", callbacks)
    window, session = Mock(), Mock()
    window.get_closed.return_value = True
    wisp.show(window, session, None, None, None)
    callback = callbacks.set_char_callback.call_args.args[1]
    callback(window._window, ord("a"))
    session.submit.assert_not_called()


def test_letterbox():
    assert point(0, 10, 800, 600, 400, 400) is None
    assert point(400, 300, 800, 600, 400, 400) == (32768, 32768)


def test_display_allows_growth_on_either_monitor(monkeypatch):
    from isharescreen.frontend.desktop import wisp

    monkeypatch.setattr(glfw, "get_monitors", lambda: [0, 1])
    monkeypatch.setattr(glfw, "get_monitor_workarea", lambda m: [
        (0, 0, 2560, 1440), (-1920, 0, 1920, 900)][m])
    monkeypatch.setattr(glfw, "get_monitor_content_scale", lambda m: [(1.5, 1.5), (1, 1)][m])
    assert wisp.viewer_screen() == (1920, 960, 2)


def test_messages_forwards_free_window_resizes(monkeypatch):
    from isharescreen.frontend.desktop import wisp
    from isharescreen.proxy.wisp.protocol import pack

    callbacks = Mock()
    monkeypatch.setattr(wisp, "glfw", callbacks)
    monkeypatch.setattr(wisp, "Renderer", Mock())
    monkeypatch.setattr(wisp, "toolbar_color", lambda *_: None)
    monkeypatch.setattr(wisp, "time", Mock(monotonic=Mock(side_effect=range(100))))
    window, session = Mock(), Mock()
    session.screen = (1920, 1080, 1)
    session.app = "com.apple.MobileSMS"
    session.icon = session.chrome = session.geometry = session.notification_error = None
    frame = Mock(width=1920, height=1400)
    session.view = (1, "", frame, ())
    window.get_closed.side_effect = [False] * 10 + [True]
    callbacks.window_should_close.return_value = False
    callbacks.get_cursor_pos.return_value = (10, 10)
    callbacks.get_window_content_scale.return_value = (1, 1)
    callbacks.get_window_attrib.return_value = False
    callbacks.get_window_size.return_value = (960, 680)
    callbacks.get_framebuffer_size.side_effect = [
        (960, 680), (960, 830), (1200, 830), (720, 500), (720, 500)]
    wisp.show(window, session, None, None, None)
    assert [c.args for c in session.submit.call_args_list] == [
        (1, 14, pack("HH", w, h))
        for w, h in [(960, 680), (960, 830), (1200, 830), (720, 500)]
    ]
    callbacks.set_window_aspect_ratio.assert_not_called()
    callbacks.set_window_size.assert_not_called()


def test_us_letter_keycodes():
    keys = Keyboard()
    for row, codes in (
        ("QWERTYUIOP", (12, 13, 14, 15, 17, 16, 32, 34, 31, 35)),
        ("ASDFGHJKL", (0, 1, 2, 3, 5, 4, 38, 40, 37)),
        ("ZXCVBNM", (6, 7, 8, 9, 11, 45, 46)),
    ):
        for letter, code in zip(row, codes, strict=True):
            key = getattr(glfw, "KEY_" + letter)
            assert keys.event(key, glfw.PRESS, 0) == (code, 1, 0), letter
            assert keys.event(key, glfw.RELEASE, 0) == (code, 0, 0), letter


def test_command_and_release():
    keys = Keyboard()
    assert keys.event(glfw.KEY_C, glfw.PRESS, glfw.MOD_CONTROL) == (8, 1, 1 << 20)
    assert list(keys.release()) == [(8, 0, 0)]
    assert not keys.event(glfw.KEY_C, glfw.RELEASE, 0)


def test_focus_loss_and_wheel():
    from isharescreen.proxy.wisp.input import Controls
    sent = []
    c = Controls(lambda *event: sent.append(event))
    c.key(glfw.KEY_ENTER, glfw.PRESS, glfw.MOD_SHIFT)
    c.button(0, True, (1, 2), 0)
    c.scroll(-1, 2, (3, 4))
    c.release()
    assert sent == [
        (6, bytes.fromhex("0024 01 00020000")),
        (3, bytes.fromhex("00 01 0001 0002")),
        (5, bytes.fromhex("fff0 0020 000001 0003 0004")),
        (6, bytes.fromhex("0024 00 00000000")),
        (4, bytes.fromhex("00 01 0001 0002")),
    ]
