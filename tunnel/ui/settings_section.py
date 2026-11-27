"""Tunnel settings section widget for the AnkiMCP settings dialog.

Embeddable QWidget that displays tunnel status, control buttons, and a
scrollable event log. Designed to be placed inside a parent dialog alongside
the HTTP server status section.

UI module -- depends on ConnectionManager for tunnel state and control.
"""

from __future__ import annotations

import logging

from aqt.qt import (
    QApplication,
    QFont,
    QFrame,
    QLineEdit,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    Qt,
    QTextCharFormat,
    QTimer,
    QThread,
    pyqtSignal,
    QVBoxLayout,
    QWidget,
)

from ...config import Config
from ...connection_manager import ConnectionManager
from ..log import LogEntry, format_entry
from .registration_dialog import RegistrationDialog
from ..registration import revoke_device, request_new_pairing_code

logger = logging.getLogger(__name__)

class _PairingCodeWorker(QThread):
    succeeded = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, server_url: str, device_token: str, parent=None):
        super().__init__(parent)
        self.server_url = server_url
        self.device_token = device_token

    def run(self) -> None:
        try:
            result = request_new_pairing_code(self.server_url, self.device_token)
            self.succeeded.emit(result)
        except Exception as exc:
            logger.warning("Could not refresh AnkiMCP AI pairing code: %s", exc)
            self.failed.emit(str(exc))


class TunnelSettingsSection(QWidget):
    """Tunnel control panel for the settings dialog.

    Shows tunnel status, Connect/Disconnect/Logout buttons, URL with copy,
    user tier info, and scrollable event log.

    The widget refreshes its display every second via a QTimer to keep
    status labels current.
    """

    def __init__(
        self,
        connection_manager: ConnectionManager,
        config: Config,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        self._cm = connection_manager
        self._config = config
        self._pairing_worker: _PairingCodeWorker | None = None

        self._setup_ui()
        self._populate_log()
        self._refresh_status()

        # Connect to live log updates.
        self._cm.tunnel_log.entry_added.connect(self._on_log_entry)

        # Refresh status every second for countdown and state changes.
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self._refresh_status)
        self._refresh_timer.start(1000)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _setup_ui(self) -> None:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # -- Section header --
        header = QLabel("<b>Cloud Tunnel</b>")
        header_font = QFont()
        header_font.setPointSize(12)
        header.setFont(header_font)
        layout.addWidget(header)

        separator = QFrame(frameShape=QFrame.Shape.HLine)
        separator.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(separator)

        # -- Account username --
        username_layout = QHBoxLayout()
        username_layout.setContentsMargins(0, 0, 0, 0)
        username_layout.addWidget(QLabel("Username:"))
        self._username_edit = QLineEdit(self._config.tunnel_username)
        self._username_edit.setPlaceholderText("Chosen during registration")
        self._username_edit.setMaxLength(32)
        self._username_edit.setReadOnly(True)
        username_layout.addWidget(self._username_edit)
        layout.addLayout(username_layout)

        # -- Invitation registration --
        self._invite_container = QWidget(self)
        invite_layout = QHBoxLayout(self._invite_container)
        invite_layout.setContentsMargins(0, 0, 0, 0)
        self._invite_edit = QLineEdit()
        self._invite_edit.setPlaceholderText("Enter one-time invitation code")
        self._invite_edit.setMaxLength(40)
        invite_layout.addWidget(self._invite_edit)
        self._register_button = QPushButton("Register")
        self._register_button.clicked.connect(self._on_register)
        invite_layout.addWidget(self._register_button)
        layout.addWidget(self._invite_container)

        # -- Status area (dynamic content) --
        self._status_label = QLabel()
        self._status_label.setWordWrap(True)
        layout.addWidget(self._status_label)

        self._expiry_label = QLabel()
        self._expiry_label.setWordWrap(True)
        layout.addWidget(self._expiry_label)

        # -- URL row --
        url_layout = QHBoxLayout()
        url_layout.setContentsMargins(0, 0, 0, 0)

        self._url_label = QLabel()
        self._url_label.setWordWrap(True)
        self._url_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._url_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        url_layout.addWidget(self._url_label)

        self._copy_button = QPushButton("Copy")
        self._copy_button.setMinimumWidth(84)
        self._copy_button.clicked.connect(self._on_copy_url)
        url_layout.addWidget(self._copy_button)

        layout.addLayout(url_layout)

        # -- AI connection code --
        self._pairing_container = QWidget(self)
        pairing_layout = QHBoxLayout(self._pairing_container)
        pairing_layout.setContentsMargins(0, 0, 0, 0)
        pairing_layout.addWidget(QLabel("AI connection code:"))
        self._pairing_code_edit = QLineEdit()
        self._pairing_code_edit.setReadOnly(True)
        pairing_layout.addWidget(self._pairing_code_edit)
        self._copy_pairing_button = QPushButton("Copy")
        self._copy_pairing_button.setMinimumWidth(84)
        self._copy_pairing_button.clicked.connect(self._on_copy_pairing_code)
        pairing_layout.addWidget(self._copy_pairing_button)
        self._new_pairing_button = QPushButton("New code")
        self._new_pairing_button.setMinimumWidth(100)
        self._new_pairing_button.clicked.connect(self._on_new_pairing_code)
        pairing_layout.addWidget(self._new_pairing_button)
        layout.addWidget(self._pairing_container)

        # -- Button row --
        button_layout = QHBoxLayout()
        button_layout.setContentsMargins(0, 0, 0, 0)

        self._connect_button = QPushButton("Connect Tunnel")
        self._connect_button.clicked.connect(self._on_connect)
        button_layout.addWidget(self._connect_button)

        self._disconnect_button = QPushButton("Disconnect")
        self._disconnect_button.clicked.connect(self._on_disconnect)
        button_layout.addWidget(self._disconnect_button)

        button_layout.addStretch()

        self._logout_button = QPushButton("Logout")
        self._logout_button.clicked.connect(self._on_logout)
        button_layout.addWidget(self._logout_button)

        layout.addLayout(button_layout)

        # -- Log section --
        layout.addSpacing(4)
        log_header = QLabel("<b>Log</b>")
        layout.addWidget(log_header)

        self._log_display = QPlainTextEdit()
        self._log_display.setReadOnly(True)
        self._log_display.setMaximumHeight(150)
        log_font = QFont("Courier")
        log_font.setPointSize(10)
        self._log_display.setFont(log_font)
        self._log_display.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self._log_display)

        # -- Log action buttons --
        log_button_layout = QHBoxLayout()
        log_button_layout.setContentsMargins(0, 0, 0, 0)
        log_button_layout.addStretch()

        copy_log_button = QPushButton("Copy Log")
        copy_log_button.setMinimumWidth(100)
        copy_log_button.clicked.connect(self._on_copy_log)
        log_button_layout.addWidget(copy_log_button)

        clear_log_button = QPushButton("Clear")
        clear_log_button.setMinimumWidth(80)
        clear_log_button.clicked.connect(self._on_clear_log)
        log_button_layout.addWidget(clear_log_button)

        layout.addLayout(log_button_layout)

        self.setLayout(layout)

    # ------------------------------------------------------------------
    # Status refresh (called every second by QTimer)
    # ------------------------------------------------------------------

    def _refresh_status(self) -> None:
        """Update tunnel status and registration controls."""
        connected = self._cm.tunnel_connected
        active = self._cm.tunnel_active
        url = self._cm.tunnel_url
        credentials = self._cm.credentials_manager.load()
        user = self._cm.tunnel_user or (credentials.user if credentials else None)
        has_credentials = credentials is not None
        username = str((user or {}).get("username") or self._config.tunnel_username or "")
        self._username_edit.setText(username)
        self._invite_container.setVisible(not has_credentials)
        self._pairing_container.setVisible(has_credentials)
        self._pairing_code_edit.setText(str((credentials.user if credentials else {}).get("connection_code") or ""))

        if connected and url:
            tier = (user or {}).get("tier", "free")
            self._status_label.setText(f"Connected as <b>{username or 'Anki user'}</b>")
            self._expiry_label.setText("")
            self._expiry_label.setVisible(False)
            self._url_label.setText(f"<b>MCP URL:</b> {url}")
            self._url_label.setVisible(True)
            self._copy_button.setVisible(True)
            self._connect_button.setVisible(False)
            self._disconnect_button.setVisible(True)
            self._logout_button.setVisible(True)
        elif active:
            self._status_label.setText("Status: Connecting or reconnecting…")
            self._expiry_label.setVisible(False)
            self._url_label.setVisible(False)
            self._copy_button.setVisible(False)
            self._connect_button.setVisible(True)
            self._connect_button.setEnabled(True)
            self._connect_button.setText("Stop")
            self._disconnect_button.setVisible(False)
            self._logout_button.setVisible(False)
        else:
            self._status_label.setText("Status: Registered, waiting to connect" if has_credentials else "Status: Not registered")
            self._expiry_label.setVisible(False)
            saved_url = (credentials.user if credentials else {}).get("mcp_url")
            if saved_url:
                self._url_label.setText(f"<b>MCP URL:</b> {saved_url}")
                self._url_label.setVisible(True)
                self._copy_button.setVisible(True)
            else:
                self._url_label.setVisible(False)
                self._copy_button.setVisible(False)
            self._connect_button.setVisible(has_credentials)
            self._connect_button.setEnabled(True)
            self._connect_button.setText("Connect")
            self._disconnect_button.setVisible(False)
            self._logout_button.setVisible(has_credentials)

    # ------------------------------------------------------------------
    # Log display
    # ------------------------------------------------------------------

    def _populate_log(self) -> None:
        """Fill the log display with existing entries."""
        entries = self._cm.tunnel_log.get_entries()
        for entry in entries:
            self._append_log_entry(entry)

    def _on_log_entry(self, entry: LogEntry) -> None:
        """Handle a new log entry arriving (via Qt signal)."""
        self._append_log_entry(entry)

    def _append_log_entry(self, entry: LogEntry) -> None:
        """Append a formatted log entry to the display, with color for errors."""
        text = format_entry(entry)

        cursor = self._log_display.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)

        fmt = QTextCharFormat()
        if entry.level == "error":
            fmt.setForeground(Qt.GlobalColor.red)
        else:
            # Use the widget's default text color so it works in both
            # light and dark themes (hardcoded black is invisible in dark mode).
            fmt.setForeground(self._log_display.palette().text().color())

        cursor.insertText(text + "\n", fmt)
        self._log_display.setTextCursor(cursor)

        # Auto-scroll to bottom
        scrollbar = self._log_display.verticalScrollBar()
        if scrollbar is not None:
            scrollbar.setValue(scrollbar.maximum())

    # ------------------------------------------------------------------
    # Button handlers
    # ------------------------------------------------------------------

    def _on_register(self) -> None:
        """Redeem the user's one-time invitation and start the tunnel."""
        code = self._invite_edit.text().strip()
        dialog = RegistrationDialog(
            server_url=self._config.tunnel_server_url,
            parent=self.window(),
        )
        dialog.code_edit.setText(code)
        result = dialog.exec()
        if result != RegistrationDialog.DialogCode.Accepted or dialog.credentials is None:
            return

        credentials = dialog.credentials
        self._cm.credentials_manager.save(credentials)
        username = str(credentials.user.get("username", ""))
        self._config.tunnel_username = username
        try:
            from aqt import mw
            addon_name = __name__.split(".")[0]
            raw = mw.addonManager.getConfig(addon_name) or {}
            raw["tunnel_username"] = username
            mw.addonManager.writeConfig(addon_name, raw)
        except Exception as exc:
            logger.warning("Could not save assigned AnkiMCP username: %s", exc)

        self._invite_edit.clear()
        self._refresh_status()
        self._cm.connect_tunnel()

    def _on_connect(self) -> None:
        """Connect or stop the authenticated device tunnel."""
        if self._cm.tunnel_active:
            self._cm.disconnect_tunnel()
            self._refresh_status()
            return
        credentials = self._cm.credentials_manager.load()
        if credentials is None:
            self._on_register()
            return
        self._connect_button.setEnabled(False)
        self._connect_button.setText("Connecting…")
        self._cm.connect_tunnel()

    def _on_disconnect(self) -> None:
        """Handle Disconnect button click."""
        self._cm.disconnect_tunnel()
        self._refresh_status()

    def _on_logout(self) -> None:
        """Revoke this device and remove its local credential."""
        credentials = self._cm.credentials_manager.load()
        if credentials is not None:
            revoke_device(self._config.tunnel_server_url, credentials.access_token)
        self._cm.logout_tunnel()
        self._config.tunnel_username = ""
        self._username_edit.clear()
        self._refresh_status()

    def _on_copy_url(self) -> None:
        """Copy the personal MCP URL to clipboard."""
        url = self._cm.tunnel_url
        if not url:
            credentials = self._cm.credentials_manager.load()
            url = (credentials.user if credentials else {}).get("mcp_url")
        if url:
            QApplication.clipboard().setText(url)

    def _on_copy_pairing_code(self) -> None:
        """Copy the OAuth pairing code for ChatGPT or Claude."""
        code = self._pairing_code_edit.text().strip()
        if code:
            QApplication.clipboard().setText(code)

    def _on_new_pairing_code(self) -> None:
        """Request a fresh AI pairing code without blocking Anki's UI."""
        credentials = self._cm.credentials_manager.load()
        if credentials is None:
            return
        if self._pairing_worker is not None and self._pairing_worker.isRunning():
            return
        self._new_pairing_button.setEnabled(False)
        self._new_pairing_button.setText("Generating…")
        worker = _PairingCodeWorker(
            self._config.tunnel_server_url, credentials.access_token, self
        )
        self._pairing_worker = worker
        worker.succeeded.connect(self._on_pairing_code_ready)
        worker.failed.connect(self._on_pairing_code_failed)
        worker.start()

    def _on_pairing_code_ready(self, result: dict) -> None:
        credentials = self._cm.credentials_manager.load()
        code = str(result.get("connection_code") or "")
        if credentials is not None and code:
            credentials.user["connection_code"] = code
            self._cm.credentials_manager.save(credentials)
        self._new_pairing_button.setEnabled(True)
        self._new_pairing_button.setText("New code")
        self._refresh_status()

    def _on_pairing_code_failed(self, message: str) -> None:
        self._new_pairing_button.setEnabled(True)
        self._new_pairing_button.setText("New code")
        self._status_label.setText(f"Could not generate a new AI connection code: {message}")

    def _on_copy_log(self) -> None:
        """Copy all log entries to clipboard as plain text."""
        text = self._log_display.toPlainText()
        if text:
            QApplication.clipboard().setText(text)

    def _on_clear_log(self) -> None:
        """Clear the log display and the underlying buffer."""
        self._cm.tunnel_log.clear()
        self._log_display.clear()

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def destroy(self, *args, **kwargs) -> None:  # type: ignore[override]
        """Disconnect signals and stop timers before widget destruction.

        Explicitly disconnecting the ``entry_added`` signal prevents a
        race condition where the asyncio thread emits the signal after
        the widget starts being destroyed but before Qt's automatic
        disconnection takes effect.
        """
        self._refresh_timer.stop()
        try:
            self._cm.tunnel_log.entry_added.disconnect(self._on_log_entry)
        except (TypeError, RuntimeError):
            pass  # Already disconnected or object deleted
        super().destroy(*args, **kwargs)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        """Stop timer when widget is hidden (dialog closed)."""
        self._refresh_timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # type: ignore[override]
        """Restart timer when widget becomes visible again."""
        self._refresh_status()
        if not self._refresh_timer.isActive():
            self._refresh_timer.start(1000)
        super().showEvent(event)
