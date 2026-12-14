from __future__ import annotations

import threading

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QMessageBox

from isharescreen.gui.native_dashboard import DashboardWindow, _queue_text, _snapshot_document, _uptime
from isharescreen.gui.native_session import NativeSession
from isharescreen.tui.storage import ConnectFormValues


def test_native_dashboard_formats_diagnostics_values():
    assert _uptime(3661) == "1h 1m 1s"
    assert _queue_text({"depth": 3, "cap": 512, "drop": 2}) == "3/512 · 2 drops"
    assert _queue_text(None) == "—"


def test_bug_snapshot_contains_session_metrics_and_log_but_no_password():
    document = _snapshot_document(
        "mac.local",
        {"canvas": {"w": 1920, "h": 1080}, "decoder": "d3d11va"},
        {"loss_total": 4, "rx": {"video_pps": 700}},
        ["connected", "decoded frame"],
    )

    assert document["host"] == "mac.local"
    assert document["session"]["canvas"] == {"w": 1920, "h": 1080}
    assert document["latest"]["loss_total"] == 4
    assert document["log"] == ["connected", "decoded frame"]
    assert "password" not in str(document).lower()


@pytest.fixture
def dashboard(qt_application):
    window = DashboardWindow(NativeSession(), ConnectFormValues(
        host="mac.local", user="vincent", password="", advertise="auto",
        audio=True, curtain=True, hdr=False, share_console=False,
        alt_session=False, frontend="desktop",
    ))
    try:
        yield window
    finally:
        window.close()
        window.deleteLater()
        qt_application.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_diagnostic_values_fit_at_default_and_minimum_size(dashboard, qt_application):
    from isharescreen.gui.native_entry import _APP_STYLE

    dashboard.setStyleSheet(_APP_STYLE)
    dashboard.show()
    dashboard._on_hello({"canvas": {"w": 3440, "h": 1368, "tiles": 1}, "decoder": "mf-d3d11"})
    dashboard._on_snapshot({"audio_status": "Decoded silence", "decoder": "mf-d3d11"})
    assert "1 tile ·" in dashboard.header_label.text()
    for width, height in ((1020, 760), (760, 600)):
        dashboard.resize(width, height)
        qt_application.processEvents()
        for value in dashboard._metrics.values():
            assert value.contentsRect().height() >= value.fontMetrics().height(), value.text()


def test_session_log_follows_only_at_bottom(dashboard, qt_application):
    window = dashboard
    window.show()
    qt_application.processEvents()
    view = window.log_view
    bar = view.verticalScrollBar()
    for i in range(200):
        window._append_log(f"line {i}")
    assert bar.value() == bar.maximum() > 0
    cursor = view.textCursor()
    cursor.setPosition(view.document().findBlockByNumber(50).position())
    cursor.select(cursor.SelectionType.LineUnderCursor)
    view.setTextCursor(cursor)
    bar.setValue(45)
    window._append_log("incoming")
    assert bar.value() == 45
    assert view.textCursor().selectedText() == "line 50"
    bar.setValue(bar.maximum())
    window._append_log("following again")
    assert bar.value() == bar.maximum()


def test_session_choice_dialog_times_out_to_share_current_desktop(dashboard):
    window = dashboard
    window.SESSION_CHOICE_DIALOG_TIMEOUT_MS = 1
    completed = threading.Event()
    response: dict[str, str] = {}

    window._on_choice_requested("vincent", completed, response)
    assert not completed.is_set()
    assert len(window._choice_dialogs) == 1

    from PySide6.QtTest import QTest
    QTest.qWait(30)

    assert completed.is_set()
    assert response["choice"] == "share_console"
    assert window._choice_dialogs == []


@pytest.mark.parametrize("button,decision", [
    (QMessageBox.StandardButton.Yes, "remember"),
    (QMessageBox.StandardButton.No, "cancel"), (None, "cancel"),
])
def test_trust_prompt(dashboard, button, decision):
    completed = threading.Event()
    response = {}
    dashboard._on_trust_requested("SHA256:example", completed, response)
    box = dashboard._choice_dialogs[0]
    assert "mac.local" in box.text()
    assert "SHA256:example" in box.informativeText()
    if button:
        box.button(button).click()
    else:
        box.reject()
    assert completed.is_set()
    assert response["choice"] == decision
    assert not dashboard._choice_dialogs


def test_worker_requests_trust_through_native_launcher(dashboard, monkeypatch):
    from PySide6.QtTest import QTest
    from isharescreen.cli import _ask_host_trust

    session = dashboard.session
    session._start_choice_server()
    try:
        port = session._choice_server.server_address[1]
        monkeypatch.setenv("ISS_SESSION_CHOICE_URL", f"http://127.0.0.1:{port}/session-choice")
        monkeypatch.setenv("ISS_TRUST_TOKEN", session._trust_token)
        result = []
        worker = threading.Thread(target=lambda: result.append(
            _ask_host_trust("mac.local:5900", "SHA256:a+b/c")
        ), daemon=True)
        worker.start()
        for _ in range(100):
            QTest.qWait(10)
            if dashboard._choice_dialogs:
                break
        box = dashboard._choice_dialogs[0]
        assert "SHA256:a+b/c" in box.informativeText()
        box.button(QMessageBox.StandardButton.Yes).click()
        worker.join(timeout=2)
        assert result == ["remember"]
    finally:
        session._finish_choice_server()
