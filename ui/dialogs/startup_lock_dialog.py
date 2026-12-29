"""Darkmorphic Startup License Gate dialog reusing utils.license_manager."""

from __future__ import annotations

from PySide6.QtCore import Qt, QThread
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ui.theme import enable_windows_dark_titlebar, get_app_version
from ui.widgets.spinner import SpinnerWidget
from ui.workers import LicenseVerifyWorker
from utils.license_manager import (
    apply_local_cooldown,
    apply_local_hardware_ban,
    check_local_cooldown,
    check_local_hardware_ban,
    clear_local_ban_state,
    get_cached_license,
    get_machine_hwid,
    save_active_license_token,
)


class StartupLockDialog(QDialog):
    """Ed25519 + HWID license verification dialog with non-blocking server check."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Jarvis Maps AI v{get_app_version()} — License Verification")
        self.setMinimumSize(420, 360)
        self.resize(460, 390)
        self.setModal(True)

        self.authenticated = False
        self._attempts = 0
        self._max_attempts = 3
        self._thread: QThread | None = None
        self._worker: LicenseVerifyWorker | None = None
        self._candidate = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 24, 24, 24)

        card = QFrame(self)
        card.setObjectName("glassCardElevated")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(26, 26, 26, 24)
        lay.setSpacing(12)

        # Header
        badge_row = QHBoxLayout()
        badge = QFrame(card)
        badge.setObjectName("brandBadge")
        badge.setFixedSize(38, 38)
        bl = QHBoxLayout(badge)
        bl.setContentsMargins(0, 0, 0, 0)
        bi = QLabel("J", badge)
        bi.setAlignment(Qt.AlignCenter)
        bi.setStyleSheet("color:#fff; font-size:18px; font-weight:800; background:transparent;")
        bl.addWidget(bi)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        t = QLabel("Jarvis Maps AI Studio", card)
        t.setStyleSheet("font-size:17px; font-weight:700; color:#f8fafc; border:none; background:transparent;")
        s = QLabel("Hardware-bound Ed25519 License Activation", card)
        s.setObjectName("cardSubtitle")
        s.setStyleSheet("border:none; background:transparent;")
        titles.addWidget(t)
        titles.addWidget(s)
        badge_row.addWidget(badge)
        badge_row.addLayout(titles, 1)
        lay.addLayout(badge_row)

        lay.addSpacing(4)

        # HWID box
        hwid_row = QHBoxLayout()
        hwid_row.setSpacing(8)
        self._hwid = get_machine_hwid()
        hwid_lbl = QLabel(f"HWID: {self._hwid}", card)
        hwid_lbl.setStyleSheet(
            "font-family:'Consolas'; font-size:10px; color:#94a3b8; "
            "background:#0d111d; border:1px solid rgba(148,163,184,0.16); "
            "border-radius:8px; padding:6px 10px;"
        )
        btn_copy = QPushButton("Copy", card)
        btn_copy.setProperty("variant", "chip")
        btn_copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self._hwid))
        hwid_row.addWidget(hwid_lbl, 1)
        hwid_row.addWidget(btn_copy)
        lay.addLayout(hwid_row)

        # Key Input
        lbl_key = QLabel("License Key or Master Passcode", card)
        lbl_key.setStyleSheet("color:#cbd5e1; font-size:11px; font-weight:600; border:none; background:transparent;")
        lay.addWidget(lbl_key)

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self._entry = QLineEdit(card)
        self._entry.setPlaceholderText("Enter license key (e.g. XXXX-XXXX-XXXX)")
        self._entry.setEchoMode(QLineEdit.Password)
        self._entry.returnPressed.connect(self._verify)

        self._btn_show = QPushButton("Show", card)
        self._btn_show.setProperty("variant", "chip")
        self._btn_show.setCheckable(True)
        self._btn_show.setFixedWidth(62)
        self._btn_show.setCursor(Qt.PointingHandCursor)
        self._btn_show.setToolTip("Show or hide license key / passcode")
        self._btn_show.toggled.connect(self._toggle_password_visibility)

        key_row.addWidget(self._entry, 1)
        key_row.addWidget(self._btn_show)
        lay.addLayout(key_row)

        # Status / error label
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._spinner = SpinnerWidget(14, card)
        self._spinner.hide()
        self._status = QLabel("", card)
        self._status.setWordWrap(True)
        self._status.setStyleSheet("font-size:10px; color:#94a3b8; border:none; background:transparent;")
        status_row.addWidget(self._spinner)
        status_row.addWidget(self._status, 1)
        lay.addLayout(status_row)

        lay.addStretch(1)

        self._btn_verify = QPushButton("⚡  Verify && Unlock Studio", card)
        self._btn_verify.setProperty("variant", "primary")
        self._btn_verify.setMinimumHeight(38)
        self._btn_verify.setCursor(Qt.PointingHandCursor)
        self._btn_verify.clicked.connect(self._verify)
        lay.addWidget(self._btn_verify)

        root.addWidget(card)

        self._check_initial_lock()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_windows_dark_titlebar(self)

    def _toggle_password_visibility(self, checked: bool) -> None:
        self._entry.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        self._btn_show.setText("Hide" if checked else "Show")

    def _set_status(self, text: str, color: str = "#94a3b8") -> None:
        self._status.setText(text)
        self._status.setStyleSheet(f"font-size:10px; color:{color}; border:none; background:transparent;")

    def _check_initial_lock(self) -> None:
        banned, reason = check_local_hardware_ban()
        if banned:
            self._set_status(f"⛔ Workstation blacklisted: {reason}", "#f87171")
            self._entry.setDisabled(True)
            self._btn_verify.setDisabled(True)
            return

        cooling, secs, reason = check_local_cooldown()
        if cooling:
            mins = max(1, (secs + 59) // 60)
            self._set_status(f"⏳ {reason} Try again in ~{mins} min.", "#fbbf24")
            self._entry.setDisabled(True)
            self._btn_verify.setDisabled(True)

    def _verify(self) -> None:
        candidate = self._entry.text().strip()
        if not candidate:
            self._set_status("Please enter your license key.", "#fbbf24")
            return

        self._candidate = candidate
        self._btn_verify.setDisabled(True)
        self._entry.setDisabled(True)
        self._spinner.start()
        self._set_status("Connecting to license server (may take up to 35s on cold start)...", "#7dd3fc")

        self._thread = QThread(self)
        self._worker = LicenseVerifyWorker(candidate)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.completed.connect(self._on_result)
        self._worker.failed.connect(lambda e: self._on_result({"status": "offline", "message": e}))
        self._worker.completed.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._thread.start()

    def _on_result(self, res: dict) -> None:
        self._spinner.stop()
        status = str(res.get("status", "")).lower()

        if status == "authorized":
            clear_local_ban_state()
            save_active_license_token(res)
            self._set_status("✓ Verified! Launching studio...", "#34d399")
            self.authenticated = True
            self.accept()
            return

        if status in ("banned", "blacklisted"):
            reason = res.get("message", "Device blacklisted by license server.")
            apply_local_hardware_ban(reason)
            self._set_status(f"⛔ {reason}", "#f87171")
            return

        if status == "offline":
            cached = get_cached_license()
            if cached and cached.get("key") == self._candidate:
                self._set_status("✓ Authenticated (Signed Offline Lease).", "#34d399")
                self.authenticated = True
                self.accept()
                return
            self._set_status(
                "⚠ License server unreachable. Connect to the internet to activate or renew your offline certificate.",
                "#f87171",
            )
            self._entry.setDisabled(False)
            self._btn_verify.setDisabled(False)
            return

        if status == "error" and "429" in str(res.get("message", "")):
            self._set_status(
                "⏳ Server rate limit reached (HTTP 429). Please wait a few minutes and try again.",
                "#fbbf24",
            )
            self._entry.setDisabled(False)
            self._btn_verify.setDisabled(False)
            return

        self._attempts += 1
        remaining = self._max_attempts - self._attempts
        if remaining <= 0:
            apply_local_cooldown(900, "3 failed authentication attempts (15-minute cooldown).")
            self._set_status("⏳ Too many failed attempts. 15-minute security cooldown active.", "#f87171")
            return

        msg = res.get("message", "Invalid key or passcode.")
        self._set_status(f"Authentication failed: {msg} ({remaining} attempt(s) left)", "#f87171")
        self._entry.clear()
        self._entry.setDisabled(False)
        self._btn_verify.setDisabled(False)
        self._entry.setFocus()
