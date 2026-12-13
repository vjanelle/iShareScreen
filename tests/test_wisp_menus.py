import sys
from unittest.mock import Mock

import pytest

from isharescreen.proxy.wisp.menus import MenuBar, menu_press, menu_request
from isharescreen.proxy.wisp.protocol import Parser, message, pack, string
from isharescreen.proxy.wisp.session import Session, Selection


APP = "a.b"
BAR = string(APP) + bytes.fromhex("00 0001 0003 0004 45646974")
EDIT = string(APP) + bytes.fromhex(
    "01 0003 05 0004 45646974 0000 0000 00 0003 "
    "0001 01 0004 436f7079 0003 e29c93 0001 63 01 "
    "0002 02 "
    "0003 00 0005 5061737465 0000 0000 00")
COPY = ((3, "Edit"), (1, "Copy"))


def test_menu_wire():
    assert menu_request(APP) == bytes.fromhex("0008 12 0003 612e62 ffff")
    assert menu_request(APP, 3)[-2:] == b"\0\3"
    assert menu_press(APP, 7, COPY) == bytes.fromhex(
        "0019 13 0003 612e62 0007 02 0003 0004 45646974 0001 0004 436f7079")
    assert Parser().feed(message(108, EDIT)) == [(108, EDIT)]


def test_update_and_disable():
    bar = MenuBar().update(APP, BAR).update(APP, EDIT)
    copy, sep, paste = bar.roots[0].children
    assert copy.mark == "✓" and copy.key == "c" and copy.mods == 1
    assert sep.separator and not paste.enabled
    assert bar.allows(COPY)
    assert not bar.allows(((3, "Edit"), (3, "Paste")))
    assert not bar.allows(((3, "Edit"), (1, "Cut")))
    assert bar.update("other.app", BAR) is bar
    assert not bar.update(APP, string(APP) + b"\2" + string("Unavailable")).roots
    with pytest.raises(ValueError):
        bar.update(APP, EDIT[:-1])


def test_nested_and_depth_limit():
    menu = string(APP) + b"\1"
    parent = pack("HB", 3, 5) + string("Edit") + bytes(3) + pack("HH", 0, 1)
    child = pack("HB", 9, 1) + string("Item") + bytes(5)
    bar = MenuBar().update(APP, BAR)
    assert bar.update(APP, menu + parent * 2 + child).allows(((3, "Edit"), (3, "Edit"), (9, "Item")))
    with pytest.raises(ValueError):
        bar.update(APP, menu + parent * 17 + child)


def test_commands_bound_to_current_window():
    session = Session("mac", APP, (800, 600, 1))
    session.selection = Selection(APP, True)
    session.selection.stream = 7
    session.locked = False
    session.view = (session.epoch, "", object(), ())
    tcp = Mock()
    for data in (BAR, EDIT):
        session.control(tcp, 108, data, 0)
    session.submit(session.epoch, 19, COPY)
    session.send_commands(tcp, 0)
    tcp.sendall.assert_called_once_with(menu_press(APP, 7, COPY))
    session.submit(session.epoch, 19, COPY)
    session.clear("Locked")
    session.send_commands(tcp, 0)
    assert tcp.sendall.call_count == 1
    assert not session.menus.roots


def test_titlebar_geometry_and_clicks():
    from isharescreen.frontend.desktop.wisp_chrome import Decoration
    from isharescreen.proxy.wisp.input import point
    geometry = (800, 600, 1600, 1200)
    chrome = (40, 10, 12, 16, 16, 32, 12, 16, 16, 54, 12, 16, 16)
    visible = Decoration(geometry, chrome)
    for x, action in [(18, "close"), (40, "minimize"), (62, "zoom"), (100, None)]:
        pos = point(x, 20, 800, 600, 1600, 1200)
        assert visible.button(pos) == action
    assert visible.button(point(90, 20, 960, 600, 1600, 1200)) == "close"
    assert visible.button(None) is None
    assert Decoration(None, None).button((10, 10)) is None
    assert Decoration(geometry, (0,) * 13).button((0, 0)) is None
    renderer = Mock()
    visible.draw(renderer, 1600, 1200, True)
    renderer.set_cursor_image.assert_called_once()
    renderer.set_cursor_pos.assert_called_once()


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 menu integration")
def test_native_menu_dispatch(monkeypatch):
    import ctypes as c
    import glfw
    from isharescreen.frontend.desktop.windows_menu import NativeMenu
    from isharescreen.frontend.desktop import windows_menu
    end_menu = Mock()
    monkeypatch.setattr(windows_menu, "_end", end_menu)
    if not glfw.init():
        pytest.skip("GLFW display unavailable")
    glfw.window_hint(glfw.VISIBLE, False)
    glfw.window_hint(glfw.CLIENT_API, glfw.NO_API)
    win = glfw.create_window(640, 480, "Synthetic Wisp menu", None, None)
    glfw.default_window_hints()
    try:
        hwnd = glfw.get_win32_window(win)
        session = Mock()
        session.notifications = False
        session.view = (1, "", object(), ())
        session.menus = MenuBar().update(APP, BAR).update(APP, EDIT)
        with NativeMenu(hwnd, session) as menu:
            menu.sync(1, True, (31, 32, 36))
            assert menu.theme.dark
            command = next(i for i, path in menu.commands.items() if path == COPY)
            dispatch = c.windll.user32.SendMessageW
            dispatch(c.c_void_p(hwnd), 0x111, command, 0)
            session.submit.assert_any_call(1, 19, COPY)
            session.submit.reset_mock()
            dispatch(c.c_void_p(hwnd), 0x211, 0, 0)
            session.view = (2, "Locked", None, ())
            dispatch(c.c_void_p(hwnd), 0x113, menu.timer, 0)
            end_menu.assert_called_once()
            dispatch(c.c_void_p(hwnd), 0x212, 0, 0)
            dispatch(c.c_void_p(hwnd), 0x111, command, 0)
            session.submit.assert_not_called()
            menu.sync(2, False)
            assert not menu.commands
    finally:
        glfw.destroy_window(win)
