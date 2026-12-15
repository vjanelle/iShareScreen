import sys

import pytest

from isharescreen import cli
from isharescreen.frontend.desktop import windows_taskbar as taskbar
from isharescreen.gui import native_connect, native_entry


def test_identity_is_per_remote_app():
    identity = taskbar.app_id("MAC", "a.b")
    assert identity == taskbar.app_id("mac", "a.b")
    assert identity != taskbar.app_id("mac2", "a.b")
    assert identity != taskbar.app_id("mac", "a.c")


@pytest.mark.parametrize("frozen", [True, False])
def test_settings_route(monkeypatch, frozen):
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    target, command = taskbar.command("mac", "a.b", False, settings=True)
    args = command.split()
    if frozen:
        assert target == sys.executable
    else:
        assert args[:2] == ["-m", "isharescreen.tui.entry"]
        args = args[2:]
    calls = []
    monkeypatch.setattr(native_entry, "main", lambda argv, wisp_settings: calls.append(wisp_settings) or 0)
    assert cli.main(args) == 0
    assert calls == [("mac", "a.b", False)]


def test_settings_form(qt_application, monkeypatch):
    monkeypatch.setattr(native_connect, "load_last", lambda: pytest.fail("Read Apple profile"))
    monkeypatch.setattr(native_connect.ConnectWindow, "_restore_saved_password",
                        lambda self: pytest.fail("Read Apple credentials"))
    monkeypatch.setattr(sys, "platform", "win32")
    window = native_connect.ConnectWindow(wisp_settings=("mac", "com.apple.MobileSMS", True))
    try:
        assert window.host.text() == "mac"
        assert window.bundle.text() == "com.apple.MobileSMS"
        assert window.password.isHidden()
        assert not window.shortcut.isHidden()
        assert not window.notifications.isHidden()
        assert window.notifications.isChecked()
        window.bundle.setText("a.b")
        assert not window.notifications.isChecked()
        window.screen_sharing.click()
        assert not window.user.isHidden() and not window.password.isHidden()
        assert window.connect_button.text() == "Connect"
    finally:
        window.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Shell")
def test_saved_link(tmp_path):
    path = tmp_path / "Messages.lnk"
    taskbar.save_shortcut(path, "mac", "com.apple.MobileSMS", True)
    data = path.read_bytes()
    assert taskbar.app_id("mac", "com.apple.MobileSMS").encode("utf-16-le") in data
    assert "wisp --host mac --app com.apple.MobileSMS --notifications".encode("utf-16-le") in data
    assert "--settings".encode("utf-16-le") not in data
