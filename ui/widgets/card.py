"""Reusable glass card, section header, and KPI pill widgets."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout


class GlassCard(QFrame):
    """Elevated translucent dark surface card with hairline border."""

    def __init__(self, title: str = "", subtitle: str = "", *, elevated: bool = False, parent=None):
        super().__init__(parent)
        self.setObjectName("glassCardElevated" if elevated else "glassCard")

        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 14, 16, 14)
        self.body.setSpacing(8)

        if title:
            lbl_title = QLabel(title, self)
            lbl_title.setObjectName("cardTitle")
            self.body.addWidget(lbl_title)

        if subtitle:
            lbl_sub = QLabel(subtitle, self)
            lbl_sub.setObjectName("cardSubtitle")
            lbl_sub.setWordWrap(True)
            self.body.addWidget(lbl_sub)


class KpiPill(QFrame):
    """Compact metric pill for dashboard summary strips."""

    def __init__(self, label: str, value: str = "0", accent: str = "#f8fafc", parent=None):
        super().__init__(parent)
        self.setObjectName("kpiPill")
        self.setMinimumWidth(92)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 7, 12, 7)
        layout.setSpacing(1)

        self._label = QLabel(label.upper(), self)
        self._label.setObjectName("kpiLabel")
        self._value = QLabel(value, self)
        self._value.setObjectName("kpiValue")
        self._value.setStyleSheet(f"color: {accent};")
        self._value.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        layout.addWidget(self._label)
        layout.addWidget(self._value)

    def set_value(self, value: str | int) -> None:
        self._value.setText(str(value))
