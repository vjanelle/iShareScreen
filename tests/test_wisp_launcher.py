import pytest

from isharescreen import cli
from isharescreen.gui import connect, native_session
from isharescreen.frontend.desktop import wisp


def test_cli_and_workers(monkeypatch):
    calls = []
    monkeypatch.setattr(wisp, "run", lambda *args: calls.append(args) or 0)
    args = ["wisp", "--host", "mac", "--app", "a.b"]
    assert cli.main(args) == 0
    assert calls == [("mac", "a.b")]
    assert native_session.wisp_command("mac", "a.b", frozen=True)[1:] == ["--iss-worker", *args]
    assert native_session.wisp_command("mac", "a.b", frozen=False)[-5:] == args
    with pytest.raises(ValueError):
        native_session.wisp_command("mac", "pid:1", frozen=False)


@pytest.mark.parametrize("args", [
    ["--verbose", "--host", "macbook-pro", "--app", "com.apple.MobileSMS"],
    ["--verbose", "wisp", "--host", "macbook-pro", "--app", "com.apple.MobileSMS"],
    ["wisp", "-v", "--host=macbook-pro", "--app=com.apple.MobileSMS"],
    ["--host=macbook-pro", "--app=com.apple.MobileSMS", "-v"],
])
def test_debug_launch(monkeypatch, args):
    import sys
    from isharescreen.tui import entry
    calls = []
    monkeypatch.setattr(sys, "argv", ["iss", *args])
    monkeypatch.setattr(cli, "_setup_logging", lambda options: calls.append(options.verbose))
    monkeypatch.setattr(wisp, "run", lambda *params: calls.append(params) or 0)
    assert entry.main() == 0
    assert calls == [True, ("macbook-pro", "com.apple.MobileSMS")]


def test_browser_worker(monkeypatch):
    calls = []
    monkeypatch.setattr(connect.subprocess, "Popen", lambda cmd, **kw: calls.append(cmd))
    connect._launch({"mode": "wisp", "host": "mac", "app": "a.b", "password": "ignored"})
    assert calls == [connect.session_command() + ["wisp", "--host", "mac", "--app", "a.b"]]


def test_native_mode(qt_application, monkeypatch):
    from isharescreen.gui import native_connect
    monkeypatch.setattr(native_connect, "load_last", lambda: None)
    calls = []
    monkeypatch.setattr(native_session, "launch_wisp",
                        lambda *args, notifications: calls.append((args, notifications)))
    window = native_connect.ConnectWindow()
    window.show()
    assert window.screen_sharing.isChecked()
    assert window.user.isVisible() and window.password.isVisible()
    window.remote_app.click()
    window.host.setText("mac")
    window.bundle.setText("a.b")
    assert window.password.isHidden()
    window._on_connect()
    assert calls == [(("mac", "a.b"), False)]
    window.screen_sharing.click()
    assert window.user.isVisible() and window.password.isVisible()
    window.close()


def test_windowed_shortcut_without_stderr():
    import subprocess
    import sys
    result = subprocess.run([sys.executable, "-c",
                             "import sys; sys.stderr = None; import isharescreen.cli"])
    assert result.returncode == 0
