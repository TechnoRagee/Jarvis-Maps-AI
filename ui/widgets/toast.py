"""Non-blocking animated toast notifications for the studio shell."""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer
from PySide6.QtWidgets import QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QWidget

_COLORS = {
    "info": ("#38bdf8", "rgba(15, 23, 42, 0.96)", "rgba(56, 189, 248, 0.45)", "ℹ"),
    "success": ("#34d399", "rgba(6, 30, 26, 0.96)", "rgba(16, 185, 129, 0.50)", "✓"),
    "warning": ("#fbbf24", "rgba(38, 25, 6, 0.96)", "rgba(245, 158, 11, 0.50)", "⚠"),
    "error": ("#f87171", "rgba(42, 12, 16, 0.96)", "rgba(239, 68, 68, 0.55)", "✕"),
}


class ToastNotification(QFrame):
    """Floating toast banner anchored to the bottom-right corner of its parent window."""

    def __init__(self, parent: QWidget, message: str, level: str = "info", duration_ms: int = 3400):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowFlags(Qt.SubWindow)

        fg, bg, border, icon = _COLORS.get(level, _COLORS["info"])
        self.setStyleSheet(
            f"""
            QFrame {{
                background-color: {bg};
                border: 1px solid {border};
                border-left: 3px solid {fg};
                border-radius: 10px;
            }}
            QLabel {{
                border: none;
                background: transparent;
            }}
            """
        )

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(10)

        lbl_icon = QLabel(icon, self)
        lbl_icon.setStyleSheet(f"color: {fg}; font-size: 13px; font-weight: 700;")
        lbl_msg = QLabel(message, self)
        lbl_msg.setStyleSheet("color: #f8fafc; font-size: 11px;")
        lbl_msg.setWordWrap(True)
        lbl_msg.setMaximumWidth(360)

        layout.addWidget(lbl_icon)
        layout.addWidget(lbl_msg, 1)
        self.adjustSize()

        self._effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(180)
        self._fade.setEasingCurve(QEasingCurve.OutCubic)
        self._duration_ms = duration_ms

    def show_toast(self) -> None:
        parent = self.parentWidget()
        if parent:
            x = max(16, parent.width() - self.width() - 24)
            y = max(16, parent.height() - self.height() - 46)
            self.move(x, y)
        self.raise_()
        self.show()

        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()
        QTimer.singleShot(self._duration_ms, self._dismiss)

    def _dismiss(self) -> None:
        try:
            self._fade.finished.connect(self.close)
            self._fade.setStartValue(self._effect.opacity())
            self._fade.setEndValue(0.0)
            self._fade.start()
        except RuntimeError:
            pass


def show_toast(parent: QWidget, message: str, level: str = "info", duration_ms: int = 3400) -> None:
    """Convenience helper to display a non-blocking toast inside `parent`."""
    if parent is None:
        return
    toast = ToastNotification(parent, message, level=level, duration_ms=duration_ms)
    toast.show_toast()
