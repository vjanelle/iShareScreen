from unittest.mock import Mock

import pytest

from isharescreen.frontend.desktop import window_state as ws


@pytest.fixture
def monitors(monkeypatch, tmp_path):
    screens = [(1, "Primary", (0, 0, 1920, 1040)),
               (2, "Wide", (-3440, 0, 3440, 1400))]
    monkeypatch.setattr(ws, "_state_dir", lambda: tmp_path)
    monkeypatch.setattr(ws, "_monitors", lambda: iter(screens))
    monkeypatch.setattr(ws.glfw, "init", lambda: True)
    return screens


def test_maximize_keeps_normal_bounds_and_restores_monitor(monitors, monkeypatch):
    g = ws.glfw
    bounds = [-3100, 100, 2600, 1150]
    flags = {g.ICONIFIED: False, g.MAXIMIZED: False}
    monkeypatch.setattr(g, "get_window_pos", lambda _: bounds[:2])
    monkeypatch.setattr(g, "get_window_size", lambda _: bounds[2:])
    monkeypatch.setattr(g, "get_window_attrib", lambda _, key: flags[key])
    normal = ws.WindowState.capture(1, None)
    assert normal.monitor == "Wide"
    normal.save()
    assert ws.WindowState.load() == (normal, 2)
    flags[g.MAXIMIZED] = True
    bounds[:] = [-3440, 31, 3440, 1369]
    maximized = ws.WindowState.capture(1, normal)
    flags[g.ICONIFIED] = True
    assert ws.WindowState.capture(1, maximized) == maximized
    maximized.save()
    state, monitor = ws.WindowState.load()
    assert monitor == 2
    assert state.client[2:] == (3440, 1369)
    assert state.normal == normal.normal
    for name in ("set_window_pos", "set_window_size", "maximize_window"):
        monkeypatch.setattr(g, name, Mock())
    state.restore(1)
    g.set_window_pos.assert_called_once_with(1, -3100, 100)
    g.set_window_size.assert_called_once_with(1, 2600, 1150)
    g.maximize_window.assert_called_once_with(1)


def test_changed_or_missing_monitor(monitors):
    ws.WindowState("Wide", monitors[1][2], (-3100, 100, 2600, 1150),
                   True, (-3440, 31, 3440, 1369)).save()
    monitors[1] = (2, "Wide", (1920, 0, 1600, 900))
    state, _ = ws.WindowState.load()
    assert state.client[2:] == (1600, 869)
    assert state.normal == (1920, 32, 1600, 868)
    monitors.pop()
    assert ws.WindowState.load() is None


@pytest.mark.parametrize("content", ["{", "null", '{"area":[0,0,-1,50]}'])
def test_invalid_window_state_is_ignored(monitors, tmp_path, content):
    (tmp_path / "window.json").write_text(content)
    assert ws.WindowState.load() is None
