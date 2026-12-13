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
