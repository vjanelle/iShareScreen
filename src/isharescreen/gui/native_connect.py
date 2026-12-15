"""Native PySide6 connection window for Windows and Linux."""
from __future__ import annotations

import json
import logging
import re
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QSettings, QSignalBlocker, Qt, QUrl, Signal
from PySide6.QtGui import QAction
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QTextBrowser,
)

from .. import __version__
from ..tui.storage import ConnectFormValues, load_last
from . import credential_store

log = logging.getLogger("iss.native.ui")

_RELEASE_REPOSITORY = "vjanelle/iShareScreen"
_RELEASES_URL = f"https://github.com/{_RELEASE_REPOSITORY}/releases"
_LATEST_RELEASE_API = f"https://api.github.com/repos/{_RELEASE_REPOSITORY}/releases/latest"
_AUTOMATIC_UPDATES_KEY = "updates/automaticCheck"
_SKIPPED_VERSION_KEY = "updates/skippedVersion"
_STABLE_VERSION = re.compile(r"v?([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})")


def _newer_release(body: bytes, current_version: str) -> str | None:
    try:
        release = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    tag = release.get("tag_name")
    latest = _STABLE_VERSION.fullmatch(tag) if isinstance(tag, str) else None
    current = _STABLE_VERSION.fullmatch(current_version)
    if latest and current and tuple(map(int, latest.groups())) > tuple(map(int, current.groups())):
        return tag.removeprefix("v")
    return None

_RESOLUTIONS = [
    ("Auto — track viewer window", "auto"),
    ("3840 × 2160 · 4K UHD", "3840x2160"),
    ("3440 × 1440 · UWQHD", "3440x1440"),
    ("2560 × 1600 · WQXGA", "2560x1600"),
    ("2560 × 1440 · QHD", "2560x1440"),
    ("1920 × 1200 · WUXGA", "1920x1200"),
    ("1920 × 1080 · Full HD", "1920x1080"),
    ("1680 × 1050 · WSXGA+", "1680x1050"),
    ("1600 × 900 · HD+", "1600x900"),
    ("1366 × 768 · WXGA", "1366x768"),
    ("1280 × 720 · HD", "1280x720"),
    ("1024 × 768 · XGA", "1024x768"),
    ("800 × 600 · SVGA", "800x600"),
]
_SCALES = [("100%", "1.0"), ("150%", "1.5"), ("200%", "2.0"),
           ("250%", "2.5"), ("300%", "3.0"), ("350%", "3.5"), ("400%", "4.0")]
_DECODER_LABELS = {
    "libav-hevc420": "HEVC 4:2:0 · GPU with CPU fallback",
    "vt-hevc444": "HEVC · VideoToolbox",
    "mf-hevc444": "HEVC · Windows Media Foundation",
    "libav-hevc444": "HEVC · Generic GPU decoder",
    "qsv-hevc444": "HEVC · Intel Quick Sync",
    "libav-hevc444-sw": "HEVC · Software decoder",
    "libav-avc420": "H.264",
}


def _form_values(*, host: str, user: str, password: str, resolution: str,
                 scale: str, decoder: str, audio: bool, curtain: bool,
                 hdr: bool, session_mode: str) -> ConnectFormValues:
    mode = session_mode.lower()
    return ConnectFormValues(
        host=host.strip(),
        user=user.strip(),
        password=password,
        advertise=resolution,
        audio=audio,
        curtain=curtain,
        hdr=hdr,
        share_console=mode == "share",
        alt_session=mode == "alternate",
        frontend="desktop",
        dynamic_resolution=resolution == "auto",
        hidpi=scale,
        decoder=decoder or "auto",
        save_password=False,
    )


class ConnectWindow(QMainWindow):
    """Connect form and saved settings; the dashboard owns live sessions."""

    connect_requested = Signal(object)
    _apps_loaded = Signal(str, object, str)
    _credentials_loaded = Signal(object, int, object)
    _credential_forgotten = Signal(object, int, bool)

    def __init__(self, parent: QWidget | None = None, *, wisp_settings=None):
        super().__init__(parent)
        self.setWindowTitle("iShareScreen")
        self.setMinimumWidth(600)
        self.resize(680, 680)
        self.setObjectName("connectWindow")
        self._last = None if wisp_settings else load_last()
        self._wisp_settings = bool(wisp_settings)
        self._build_ui()
        self._restore_values()
        self._credential_identity: tuple[str, str] | None = None
        self._credential_generation = 0
        self._credentials_loaded.connect(self._apply_saved_password)
        self._credential_forgotten.connect(self._apply_forgotten_password)
        if wisp_settings:
            host, app, notifications = wisp_settings
            self.remote_app.setChecked(True)
            self.host.setText(host)
            self.bundle.setText(app)
            self.notifications.setChecked(notifications)
        else:
            self._restore_saved_password()
        self.host.editingFinished.connect(self._restore_saved_password)
        self.user.editingFinished.connect(self._restore_saved_password)
        self.host.textEdited.connect(self._invalidate_identity)
        self.user.textEdited.connect(self._invalidate_identity)
        self.password.textEdited.connect(self._invalidate_credential_read)
        self.save_password.clicked.connect(self._invalidate_credential_read)
        self._settings = QSettings("iShareScreen", "iShareScreen")
        self._update_network = QNetworkAccessManager(self)
        self._update_prompt: QMessageBox | None = None
        self._update_reply: QNetworkReply | None = None
        self._manual_update_check = False
        self._offered_update: str | None = None
        help_menu = self.menuBar().addMenu("&Help")
        self._check_updates_action = help_menu.addAction("Check for Updates")
        self._check_updates_action.triggered.connect(lambda: self._check_for_updates(manual=True))
        self._automatic_updates = help_menu.addAction("Check for Updates Automatically")
        self._automatic_updates.setCheckable(True)
        self._automatic_updates.setChecked(self._settings.value(_AUTOMATIC_UPDATES_KEY, True, type=bool))
        self._automatic_updates.toggled.connect(self._set_automatic_update_check)
        help_menu.addSeparator()
        licenses_action = QAction("Open-source licenses", self)
        licenses_action.triggered.connect(self._show_licenses)
        help_menu.addAction(licenses_action)

    def check_for_updates_on_startup(self) -> None:
        if not self._settings.contains(_AUTOMATIC_UPDATES_KEY):
            if self._update_prompt is None:
                yes = QMessageBox.StandardButton.Yes
                no = QMessageBox.StandardButton.No
                prompt = QMessageBox(
                    QMessageBox.Icon.Question, "Automatic Update Checks",
                    "Check GitHub for new iShareScreen releases when the app starts?",
                    yes | no, self,
                )
                prompt.button(yes).setText("Check Automatically")
                prompt.button(no).setText("Don’t Check Automatically")
                prompt.setDefaultButton(yes)
                prompt.setEscapeButton(no)
                prompt.finished.connect(self._finish_update_prompt)
                self._update_prompt = prompt
                prompt.open()
            return
        if self._automatic_updates.isChecked():
            self._check_for_updates(manual=False)

    def _finish_update_prompt(self, result: int) -> None:
        prompt, self._update_prompt = self._update_prompt, None
        prompt.deleteLater()
        if result not in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No):
            return
        enabled = result == QMessageBox.StandardButton.Yes
        with QSignalBlocker(self._automatic_updates):
            self._automatic_updates.setChecked(enabled)
        self._set_automatic_update_check(enabled)
        if enabled:
            self._check_for_updates(manual=False)

    def _set_automatic_update_check(self, enabled: bool) -> None:
        self._settings.setValue(_AUTOMATIC_UPDATES_KEY, enabled)
        self._settings.sync()
        if not enabled and self._update_reply is not None and not self._manual_update_check:
            self._update_reply.abort()

    def _check_for_updates(self, *, manual: bool) -> None:
        if manual:
            self._manual_update_check = True
            self._skip_update.hide()
            self._update_notice.setText("Checking for updates…")
            self._update_notice.show()
        if self._update_reply is None:
            request = QNetworkRequest(QUrl(_LATEST_RELEASE_API))
            request.setRawHeader(b"Accept", b"application/vnd.github+json")
            request.setRawHeader(b"User-Agent", b"iShareScreen")
            request.setTransferTimeout(5000)
            self._update_reply = self._update_network.get(request)
            self._update_reply.finished.connect(self._finish_update_check)

    def _finish_update_check(self) -> None:
        reply, self._update_reply = self._update_reply, None
        manual, self._manual_update_check = self._manual_update_check, False
        try:
            if not manual and not self._automatic_updates.isChecked():
                return
            if reply.error() != QNetworkReply.NetworkError.NoError:
                if manual:
                    self._update_notice.setText("Could not check for updates.")
                return
            version = _newer_release(bytes(reply.readAll()), __version__)
            if version:
                skipped = version == self._settings.value(_SKIPPED_VERSION_KEY, "", type=str)
                if skipped and not manual:
                    return
                self._offered_update = version
                self._update_notice.setText(
                    f'iShareScreen {version} is available. <a href="{_RELEASES_URL}">View releases</a>'
                )
                self._update_notice.show()
                self._skip_update.setVisible(not skipped)
            elif manual:
                self._update_notice.setText("No newer stable release found.")
        finally:
            reply.deleteLater()

    def _skip_offered_update(self) -> None:
        if self._offered_update is None:
            return
        self._settings.setValue(_SKIPPED_VERSION_KEY, self._offered_update)
        self._settings.sync()
        self._offered_update = None
        self._update_notice.hide()
        self._skip_update.hide()

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("connectSurface")
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(32, 18, 32, 18)
        outer.setSpacing(10)

        brand = QHBoxLayout()
        mark = QLabel("iS")
        mark.setObjectName("brandMark")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(48, 48)
        heading = QVBoxLayout()
        title = QLabel("iShareScreen")
        title.setObjectName("title")
        subtitle = QLabel("Connect to a Mac")
        subtitle.setObjectName("subtitle")
        heading.addWidget(title)
        heading.addWidget(subtitle)
        brand.addWidget(mark)
        brand.addSpacing(14)
        brand.addLayout(heading, 1)
        outer.addLayout(brand)

        rule = QFrame()
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setObjectName("rule")
        outer.addWidget(rule)

        self.host = QLineEdit()
        self.host.setPlaceholderText("Mac hostname or IP address")
        self.user = QLineEdit()
        self.user.setPlaceholderText("macOS account name")
        self.password = QLineEdit()
        self.password.setPlaceholderText("Password")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.save_password = QCheckBox(
            "Save password in Windows Credential Manager" if sys.platform == "win32"
            else "Save password in desktop keyring (KDE / GNOME)")
        self.forget_password = QPushButton("Forget saved password")
        self.forget_password.clicked.connect(self._forget_saved_password)
        self.host.setClearButtonEnabled(True)
        self.user.setClearButtonEnabled(True)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(24)
        form.setVerticalSpacing(9)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.connection = QButtonGroup(self)
        self.screen_sharing = QPushButton("Screen Sharing")
        self.remote_app = QPushButton("Wisp Remote App")
        modes = QHBoxLayout()
        modes.setSpacing(8)
        for button in (self.screen_sharing, self.remote_app):
            button.setCheckable(True)
            self.connection.addButton(button)
            modes.addWidget(button, 1)
        self.screen_sharing.setChecked(True)
        self.bundle = QLineEdit()
        self.bundle.setPlaceholderText("Mac bundle ID, e.g. com.apple.MobileSMS")
        self.pick_app = QPushButton("Choose app…")
        self.pick_app.clicked.connect(self._list_apps)
        self._apps_loaded.connect(self._show_apps)
        self.app_menu = QMenu(self)
        self.app_menu.triggered.connect(lambda action: self.bundle.setText(action.data()))
        self.host.textChanged.connect(self.app_menu.hide)
        self.app_row = QHBoxLayout()
        self.app_row.setSpacing(8)
        self.app_row.addWidget(self.bundle, 1)
        self.app_row.addWidget(self.pick_app)
        self.shortcut = QPushButton("Save Windows shortcut…")
        self.shortcut.clicked.connect(self._save_shortcut)
        form.addRow("Connection", modes)
        form.addRow("Host", self.host)
        form.addRow("Application", self.app_row)
        form.addRow("", self.shortcut)
        self.notifications = QCheckBox("New message alerts from Mac Shortcuts")
        self.notifications.setToolTip("Receive generic alerts from the connected Mac on UDP 7880.")
        form.addRow("", self.notifications)
        form.setRowVisible(self.notifications, False)
        self.bundle.textChanged.connect(self._show_alert_option)
        form.setRowVisible(self.app_row, False)
        form.setRowVisible(self.shortcut, False)
        self.form = form
        self._desktop_start = form.rowCount()
        form.addRow("Username", self.user)
        form.addRow("Password", self.password)
        form.addRow("", self.save_password)
        form.addRow("", self.forget_password)
        section_rule = QFrame()
        section_rule.setFrameShape(QFrame.Shape.HLine)
        section_rule.setObjectName("rule")
        form.addRow(section_rule)

        self.resolution = QComboBox()
        for label, value in _RESOLUTIONS:
            self.resolution.addItem(label, value)
        self.scale = QComboBox()
        for label, value in _SCALES:
            self.scale.addItem(label, value)
        self.decoder = QComboBox()
        self._populate_decoders()
        self.session_mode = QComboBox()
        self.session_mode.addItem("Automatic · ask if someone is signed in", "auto")
        self.session_mode.addItem("Share the current desktop", "share")
        self.session_mode.addItem("Use a separate desktop", "alternate")
        form.addRow("Resolution", self.resolution)
        form.addRow("Display scale", self.scale)
        form.addRow("Video decoder", self.decoder)
        form.addRow("Mac session", self.session_mode)
        outer.addLayout(form)

        checks = QHBoxLayout()
        checks.setSpacing(20)
        self.audio = QCheckBox("Play Mac audio")
        self.curtain = QCheckBox("Blank Mac's physical screen")
        self.hdr = QCheckBox("HDR capable")
        self.curtain.setToolTip("Use a private virtual display while viewing.")
        checks.addWidget(self.audio)
        checks.addWidget(self.curtain)
        checks.addWidget(self.hdr)
        checks.addStretch(1)
        outer.addLayout(checks)

        self.message = QLabel("Your password is used for this session. Saving is controlled by the checkbox.")
        self.message.setObjectName("formMessage")
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        outer.addWidget(self.message)

        self._update_notice = QLabel()
        self._update_notice.setTextFormat(Qt.TextFormat.RichText)
        self._update_notice.setOpenExternalLinks(True)
        self._update_notice.setWordWrap(True)
        self._update_notice.hide()
        self._skip_update = QPushButton("Skip This Version")
        self._skip_update.clicked.connect(self._skip_offered_update)
        self._skip_update.hide()
        update_row = QHBoxLayout()
        update_row.addWidget(self._update_notice, 1)
        update_row.addWidget(self._skip_update)
        outer.addLayout(update_row)

        outer.addStretch(1)
        self.connect_button = QPushButton("Connect")
        self.connect_button.setObjectName("connectButton")
        self.connect_button.setMinimumHeight(46)
        self.connect_button.setDefault(True)
        self.connect_button.clicked.connect(self._on_connect)
        self.password.returnPressed.connect(self._on_connect)
        outer.addWidget(self.connect_button)
        self.remote_app.toggled.connect(self._change_mode)
        self.bundle.returnPressed.connect(self._on_connect)

    def _list_apps(self):
        from ..proxy.wisp.session import Stop, list_apps

        host = self.host.text().strip()
        if not host:
            self.message.setText("Enter a Mac host to choose an app.")
            self.host.setFocus()
            return
        self.pick_app.setEnabled(False)
        self.pick_app.setText("Loading…")
        self.connect_button.setEnabled(False)

        def fetch():
            try:
                apps = list_apps(host)
                error = ""
            except (Stop, OSError, ValueError) as exc:
                apps, error = [], str(exc)
            try:
                self._apps_loaded.emit(host, apps, error)
            except RuntimeError:
                pass  # The launcher closed during discovery.

        threading.Thread(target=fetch, daemon=True, name="wisp-apps").start()

    def _show_apps(self, host, apps, error):
        self.pick_app.setText("Choose app…")
        self.pick_app.setEnabled(True)
        self.connect_button.setEnabled(True)
        if not self.remote_app.isChecked() or self.host.text().strip() != host:
            return
        if not apps:
            self.message.setText(error or "Wisp listed no apps. Open one on the Mac or enter a bundle ID.")
            return
        self.message.setText("Choose an app or enter its bundle ID.")
        self.app_menu.clear()
        for bundle, name in apps:
            label = name.replace("&", "&&")
            action = self.app_menu.addAction(f"{label}    {bundle}" if name != bundle else bundle)
            action.setData(bundle)
        self.app_menu.popup(self.bundle.mapToGlobal(self.bundle.rect().bottomLeft()))

    def _show_alert_option(self):
        visible = (self.remote_app.isChecked() and sys.platform == "win32"
                   and self.bundle.text().strip() == "com.apple.MobileSMS")
        self.form.setRowVisible(self.notifications, visible)
        if not visible:
            self.notifications.setChecked(False)

    def _change_mode(self, remote):
        self._invalidate_credential_read()
        self.form.setRowVisible(self.app_row, remote)
        self.form.setRowVisible(self.shortcut, remote and sys.platform == "win32")
        self._show_alert_option()
        for row in range(self._desktop_start, self.form.rowCount()):
            self.form.setRowVisible(row, not remote)
        for widget in (self.audio, self.curtain, self.hdr):
            widget.setVisible(not remote)
        self.connect_button.setText("Open new viewer" if remote and self._wisp_settings else "Connect")
        self.message.setText("Wisp uses Tailscale. No Mac username or password is needed." if remote else
                             "Your password is used for this session. Saving is controlled by the checkbox.")
        if not self.isMaximized():
            self.centralWidget().layout().activate()
            self.layout().activate()
            self.resize(self.width(), 460 if remote else 680)
        if not remote:
            self._credential_identity = None
            self._restore_saved_password()

    def _save_shortcut(self):
        from .native_session import save_wisp_shortcut
        from PySide6.QtCore import QStandardPaths
        import subprocess
        desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
        path, _ = QFileDialog.getSaveFileName(self, "Save Wisp shortcut",
                                              str(Path(desktop) / "Wisp.lnk"), "Shortcut (*.lnk)")
        if path:
            try:
                save_wisp_shortcut(path, self.host.text().strip(), self.bundle.text().strip(),
                                   notifications=self.notifications.isChecked())
                self.message.setText("Shortcut saved.")
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                self.show_error(str(exc))

    def _populate_decoders(self) -> None:
        self.decoder.addItem("Auto · best available", "auto")
        try:
            from ..proxy.media.registry import all_specs
            for spec in all_specs():
                try:
                    if not spec.supported_here():
                        continue
                except Exception:
                    continue
                label = _DECODER_LABELS.get(spec.name, spec.name)
                self.decoder.addItem(label, spec.name)
        except Exception as exc:
            log.warning("decoder choices unavailable: %s", exc)

    def _restore_values(self) -> None:
        last = self._last
        if last is None:
            self.resolution.setCurrentIndex(0)
            self.scale.setCurrentIndex(0)
            self.audio.setChecked(True)
            self.curtain.setChecked(True)
            return
        self.host.setText(last.host)
        self.user.setText(last.user)
        self._select_data(self.resolution, last.advertise or "auto")
        self._select_data(self.scale, last.hidpi if last.hidpi != "auto" else "1.0")
        self._select_data(self.decoder, last.decoder)
        self._select_data(self.session_mode,
                          "alternate" if last.alt_session else "share" if last.share_console else "auto")
        self.audio.setChecked(last.audio)
        self.curtain.setChecked(last.curtain)
        self.hdr.setChecked(last.hdr)

    def _restore_saved_password(self) -> None:
        if self.remote_app.isChecked():
            return
        identity = (self.host.text().strip(), self.user.text().strip())
        if identity == self._credential_identity:
            return
        self._credential_identity = identity
        self._credential_generation += 1
        generation = self._credential_generation
        self.password.clear()
        self.save_password.setChecked(False)
        if not all(identity):
            return
        def read() -> None:
            try:
                password = credential_store.read_password(*identity)
            except OSError:
                log.warning("Could not read saved credential; enter a password manually.")
                password = None
            try:
                self._credentials_loaded.emit(identity, generation, password)
            except RuntimeError:
                pass  # the window was destroyed while the desktop prompt ran

        threading.Thread(target=read, daemon=True, name="iss-keyring-read").start()

    def _apply_saved_password(self, identity, generation: int, password) -> None:
        current = (self.host.text().strip(), self.user.text().strip())
        if (identity != current or identity != self._credential_identity
                or generation != self._credential_generation or self.password.text()):
            return
        if password is not None:
            self.password.setText(password)
            self.save_password.setChecked(True)

    def _invalidate_credential_read(self, *_args) -> None:
        self._credential_generation += 1

    def _invalidate_identity(self, *_args) -> None:
        self._invalidate_credential_read()
        self.password.clear()
        self.save_password.setChecked(False)

    def _forget_saved_password(self) -> None:
        identity = (self.host.text().strip(), self.user.text().strip())
        if not all(identity):
            self.show_error("Enter the host and account whose saved password should be forgotten.")
            return
        self._invalidate_credential_read()
        generation = self._credential_generation
        self.forget_password.setEnabled(False)
        def forget() -> None:
            try:
                credential_store.delete_password(*identity)
                success = True
            except OSError:
                success = False
            try:
                self._credential_forgotten.emit(identity, generation, success)
            except RuntimeError:
                pass
        threading.Thread(target=forget, daemon=True, name="iss-keyring-forget").start()

    def _apply_forgotten_password(self, identity, generation: int, success: bool) -> None:
        self.forget_password.setEnabled(True)
        current = (self.host.text().strip(), self.user.text().strip())
        if identity != current or generation != self._credential_generation:
            return
        if not success:
            self.show_error("Could not forget the password. Unlock the desktop keyring and try again.")
            return
        self.password.clear()
        self.save_password.setChecked(False)
        self.message.setText("Saved password forgotten.")

    @staticmethod
    def _select_data(combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _on_connect(self) -> None:
        if not self.pick_app.isEnabled() and self.remote_app.isChecked():
            return
        host = self.host.text().strip()
        if self.remote_app.isChecked():
            from .native_session import launch_wisp
            try:
                launch_wisp(host, self.bundle.text().strip(), notifications=self.notifications.isChecked())
                self.message.setText("Started the Wisp viewer.")
            except (ValueError, OSError) as exc:
                self.show_error(str(exc))
            return
        user = self.user.text().strip()
        password = self.password.text()
        if not host or not user or not password:
            self.show_error("Enter the Mac host, account name, and password to connect.")
            return
        values = _form_values(
            host=host,
            user=user,
            password=password,
            resolution=str(self.resolution.currentData()),
            scale=str(self.scale.currentData()),
            decoder=str(self.decoder.currentData()),
            audio=self.audio.isChecked(),
            curtain=self.curtain.isChecked(),
            hdr=self.hdr.isChecked(),
            session_mode=str(self.session_mode.currentData()),
        )
        values.save_password = self.save_password.isChecked()
        values.remember_password = values.save_password
        self.connect_button.setEnabled(False)
        self.connect_button.setText("Starting…")
        self.message.setText("Starting the native viewer…")
        self.message.setObjectName("formMessage")
        self.style().unpolish(self.message)
        self.style().polish(self.message)
        self.connect_requested.emit(values)

    def show_error(self, message: str) -> None:
        self.message.setText(message)
        self.message.setObjectName("formError")
        self.connect_button.setEnabled(True)
        self.connect_button.setText("Connect")
        self.style().unpolish(self.message)
        self.style().polish(self.message)

    def reset_after_disconnect(self) -> None:
        self.password.clear()
        self._credential_identity = None
        self._restore_saved_password()
        self.connect_button.setEnabled(True)
        self.connect_button.setText("Connect")
        self.message.setText("Your password is used for this session. Saving is controlled by the checkbox.")

    def _show_licenses(self) -> None:
        root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3]))
        license_dir = root / "licenses"
        if not license_dir.exists():
            license_dir = Path(__file__).resolve().parents[3] / "packaging" / "windows" / "licenses"
        license_files = sorted(license_dir.glob("*.txt"))
        project_license = license_dir / "AGPL-3.0.txt"
        if not project_license.exists():
            project_license = license_dir / "LICENSE"
        if not project_license.exists():
            project_license = root / "LICENSE"
        if not project_license.exists():
            project_license = Path(__file__).resolve().parents[3] / "LICENSE"
        license_files.append(project_license)
        sections = []
        for path in license_files:
            try:
                sections.append(f"===== {path.name} =====\n\n{path.read_text(encoding='utf-8')}")
            except OSError:
                continue
        dialog = QDialog(self)
        dialog.setWindowTitle("Open-source licenses")
        dialog.resize(720, 620)
        layout = QVBoxLayout(dialog)
        browser = QTextBrowser(dialog)
        browser.setOpenExternalLinks(True)
        browser.setPlainText("\n\n".join(sections) or "License information is unavailable.")
        layout.addWidget(browser)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()


__all__ = ["ConnectWindow", "_form_values"]
