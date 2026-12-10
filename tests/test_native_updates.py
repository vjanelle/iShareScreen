from __future__ import annotations

import json
from unittest.mock import Mock

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QSettings
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import QApplication, QMessageBox

from isharescreen.gui import native_connect
from isharescreen.gui.native_connect import ConnectWindow, _newer_release


@pytest.fixture
def update_settings(monkeypatch, tmp_path):
    path = str(tmp_path / "settings.ini")
    monkeypatch.setattr(native_connect, "QSettings", lambda *_: QSettings(path, QSettings.Format.IniFormat))
    monkeypatch.setattr(native_connect, "load_last", lambda: None)
    return QSettings(path, QSettings.Format.IniFormat)


@pytest.mark.parametrize(("tag", "expected"), [
    ("v0.10.0", "0.10.0"),
    ("v0.3.1", None),
    ("v0.2.9", None),
    ("v0.4.0-rc1", None),
    ("<a href='https://example.com'>v1.0.0</a>", None),
])
def test_release_check_compares_stable_versions_numerically(tag, expected):
    assert _newer_release(json.dumps({"tag_name": tag}).encode(), "0.3.1") == expected


@pytest.mark.parametrize("body", [b"not JSON", b"[]", b'{"tag_name": 3}',
                                  b'{"tag_name": "v1.0.0", "prerelease": true}',
                                  b'{"tag_name": "v1.0.0", "draft": true}'])
def test_release_check_ignores_invalid_or_unpublished_results(body):
    assert _newer_release(body, "0.3.1") is None


@pytest.mark.parametrize("enabled", [False, True])
def test_startup_asks_once_before_automatic_checks(monkeypatch, update_settings, enabled):
    app = QApplication.instance() or QApplication([])
    check = Mock()
    monkeypatch.setattr(ConnectWindow, "_check_for_updates", check)
    window = ConnectWindow()
    window.check_for_updates_on_startup()
    check.assert_not_called()
    prompt = window.findChild(QMessageBox)
    assert prompt is not None and prompt.isVisible()
    choice = QMessageBox.StandardButton.Yes if enabled else QMessageBox.StandardButton.No
    prompt.button(choice).click()
    assert update_settings.value(native_connect._AUTOMATIC_UPDATES_KEY, type=bool) is enabled
    assert check.call_count == int(enabled)
    window.close()

    reopened = ConnectWindow()
    reopened.check_for_updates_on_startup()
    assert reopened.findChild(QMessageBox) is None
    assert reopened._automatic_updates.isChecked() is enabled
    assert check.call_count == 2 * int(enabled)
    reopened.close()
    app.processEvents()


def test_automatic_preference_persists_without_saving_a_connection(monkeypatch, update_settings):
    app = QApplication.instance() or QApplication([])
    update_settings.setValue(native_connect._AUTOMATIC_UPDATES_KEY, True)
    check = Mock()
    monkeypatch.setattr(ConnectWindow, "_check_for_updates", check)

    window = ConnectWindow()
    assert window._automatic_updates.isChecked()
    window.check_for_updates_on_startup()
    check.assert_called_once_with(manual=False)
    window._automatic_updates.trigger()
    window.close()

    reopened = ConnectWindow()
    assert not reopened._automatic_updates.isChecked()
    reopened.check_for_updates_on_startup()
    check.assert_called_once()
    reopened._check_updates_action.trigger()
    check.assert_called_with(manual=True)
    reopened.close()
    app.processEvents()


def test_background_check_only_shows_new_releases_and_manual_errors(update_settings):
    app = QApplication.instance() or QApplication([])
    update_settings.setValue(native_connect._AUTOMATIC_UPDATES_KEY, True)
    window = ConnectWindow()
    network = Mock()
    window._update_network = network
    reply = network.get.return_value
    reply.error.return_value = QNetworkReply.NetworkError.HostNotFoundError

    window.check_for_updates_on_startup()
    callback = reply.finished.connect.call_args.args[0]
    callback()
    assert window._update_notice.isHidden()

    window._check_updates_action.trigger()
    callback()
    assert window._update_notice.text() == "Could not check for updates."

    reply.error.return_value = QNetworkReply.NetworkError.NoError
    reply.readAll.return_value = b'{"tag_name":"v99.1.0","html_url":"https://example.com"}'
    window._check_updates_action.trigger()
    callback()
    assert "iShareScreen 99.1.0 is available" in window._update_notice.text()
    assert "https://github.com/vjanelle/iShareScreen/releases" in window._update_notice.text()
    assert "example.com" not in window._update_notice.text()
    assert reply.deleteLater.call_count == 3
    window.close()
    app.processEvents()


def test_skip_applies_to_one_startup_notice_and_survives_reopening(update_settings):
    app = QApplication.instance() or QApplication([])
    update_settings.setValue(native_connect._AUTOMATIC_UPDATES_KEY, True)
    network = Mock()
    reply = network.get.return_value
    reply.error.return_value = QNetworkReply.NetworkError.NoError
    reply.readAll.return_value = b'{"tag_name":"v99.1.0"}'

    first = ConnectWindow()
    first._update_network = network
    first.check_for_updates_on_startup()
    reply.finished.connect.call_args.args[0]()
    assert "99.1.0" in first._update_notice.text()
    assert not first._skip_update.isHidden()
    first._skip_update.click()
    assert first._update_notice.isHidden()
    first.close()

    reopened = ConnectWindow()
    reopened._update_network = network
    assert reopened._automatic_updates.isChecked()
    reopened.check_for_updates_on_startup()
    reply.finished.connect.call_args.args[0]()
    assert reopened._update_notice.isHidden()

    reopened._check_updates_action.trigger()
    reply.finished.connect.call_args.args[0]()
    assert "99.1.0" in reopened._update_notice.text()
    assert reopened._skip_update.isHidden()
    reopened.close()

    reply.readAll.return_value = b'{"tag_name":"v99.2.0"}'
    next_release = ConnectWindow()
    next_release._update_network = network
    next_release.check_for_updates_on_startup()
    reply.finished.connect.call_args.args[0]()
    assert "99.2.0" in next_release._update_notice.text()
    assert not next_release._skip_update.isHidden()
    next_release.close()
    app.processEvents()
