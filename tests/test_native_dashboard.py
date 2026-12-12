from __future__ import annotations

import threading

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent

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
