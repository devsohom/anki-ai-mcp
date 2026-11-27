"""Invitation-code registration dialog for the hosted AnkiMCP relay."""
from __future__ import annotations

import logging

from aqt.qt import (
    QDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QThread, QVBoxLayout, pyqtSignal,
)

from ...credentials import Credentials
from ..registration import register_with_invitation

logger = logging.getLogger(__name__)


class _RegistrationWorker(QThread):
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, server_url: str, invitation_code: str, username: str, parent=None):
        super().__init__(parent)
        self.server_url = server_url
        self.invitation_code = invitation_code
        self.username = username

    def run(self) -> None:
        try:
            credentials = register_with_invitation(
                self.server_url, self.invitation_code, self.username
            )
        except Exception as exc:
            logger.warning("AnkiMCP invitation registration failed: %s", exc)
            self.failed.emit(str(exc))
            return
        self.succeeded.emit(credentials)


class RegistrationDialog(QDialog):
    """Collect a single-use invitation and redeem it off the UI thread."""

    def __init__(self, server_url: str, parent=None):
        super().__init__(parent)
        self.server_url = server_url
        self.credentials: Credentials | None = None
        self._worker: _RegistrationWorker | None = None
        self.setWindowTitle("Register AnkiMCP")
        self.setMinimumWidth(430)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Choose your AnkiMCP username and enter your invitation code."))

        form = QFormLayout()
        self.username_edit = QLineEdit()
        self.username_edit.setPlaceholderText("e.g. alex_123")
        self.username_edit.setMaxLength(32)
        self.username_edit.setToolTip("3–32 lowercase letters, numbers, hyphens or underscores.")
        form.addRow("Username:", self.username_edit)

        self.confirm_username_edit = QLineEdit()
        self.confirm_username_edit.setPlaceholderText("Enter your username again")
        self.confirm_username_edit.setMaxLength(32)
        form.addRow("Confirm username:", self.confirm_username_edit)

        self.code_edit = QLineEdit()
        self.code_edit.setPlaceholderText("ANKI-XXXX-XXXX-XXXX")
        self.code_edit.setMaxLength(40)
        form.addRow("Invitation code:", self.code_edit)
        layout.addLayout(form)

        self.status = QLabel("Your username forms your personal MCP URL. Your AI connection code is generated after registration. Your Anki collection stays on this computer.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.register_button = QPushButton("Register and connect")
        self.register_button.clicked.connect(self._register)
        buttons.addWidget(self.register_button)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def _register(self) -> None:
        username = self.username_edit.text().strip().lower()
        confirmed = self.confirm_username_edit.text().strip().lower()
        code = self.code_edit.text().strip()
        import re
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{2,31}", username):
            self.status.setText("Username must be 3–32 characters, start with a letter or number, and use only lowercase letters, numbers, hyphens or underscores.")
            return
        if username != confirmed:
            self.status.setText("The usernames do not match. Check both fields.")
            return
        if len(code) < 12:
            self.status.setText("Enter the invitation code supplied by the administrator.")
            return
        self.register_button.setEnabled(False)
        self.username_edit.setEnabled(False)
        self.confirm_username_edit.setEnabled(False)
        self.code_edit.setEnabled(False)
        self.status.setText("Redeeming invitation and creating your private connection…")
        self._worker = _RegistrationWorker(self.server_url, code, username, self)
        self._worker.succeeded.connect(self._on_success)
        self._worker.failed.connect(self._on_failure)
        self._worker.start()

    def _on_success(self, credentials: Credentials) -> None:
        self.credentials = credentials
        username = credentials.user.get("username", "your account")
        self.status.setText(f"Registered successfully as {username}.")
        if self._worker is not None:
            self._worker.wait(1000)
        self.accept()

    def _on_failure(self, message: str) -> None:
        self.status.setText(message)
        self.register_button.setEnabled(True)
        self.username_edit.setEnabled(True)
        self.confirm_username_edit.setEnabled(True)
        self.code_edit.setEnabled(True)

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(1000)
        super().closeEvent(event)
