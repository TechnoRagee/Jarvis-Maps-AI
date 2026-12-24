"""Placeholder view for tabs scheduled in Milestones 2–3."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ui.widgets.card import GlassCard


class PlaceholderTab(QWidget):
    """Clean darkmorphic card indicating an upcoming migration milestone."""

    def __init__(self, icon: str, title: str, milestone: str, description: str, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(36, 36, 36, 36)
        root.addStretch(1)

        card = GlassCard(elevated=True, parent=self)
        card.setMaximumWidth(520)
        card.body.setContentsMargins(32, 28, 32, 28)
        card.body.setSpacing(10)

        lbl_icon = QLabel(icon, card)
        lbl_icon.setStyleSheet("font-size: 32px; background: transparent; border: none;")
        lbl_icon.setAlignment(Qt.AlignCenter)

        lbl_title = QLabel(title, card)
        lbl_title.setStyleSheet("font-size: 18px; font-weight: 700; color: #f8fafc; background: transparent; border: none;")
        lbl_title.setAlignment(Qt.AlignCenter)

        lbl_ms = QLabel(f"Scheduled for {milestone}", card)
        lbl_ms.setStyleSheet(
            "color: #38bdf8; background-color: rgba(6, 182, 212, 0.14); "
            "border: 1px solid rgba(6, 182, 212, 0.30); border-radius: 10px; "
            "padding: 3px 12px; font-size: 10px; font-weight: 600;"
        )
        lbl_ms.setAlignment(Qt.AlignCenter)

        lbl_desc = QLabel(description, card)
        lbl_desc.setWordWrap(True)
        lbl_desc.setAlignment(Qt.AlignCenter)
        lbl_desc.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent; border: none;")

        card.body.addWidget(lbl_icon)
        card.body.addWidget(lbl_title)
        card.body.addWidget(lbl_ms, 0, Qt.AlignCenter)
        card.body.addWidget(lbl_desc)

        root.addWidget(card, 0, Qt.AlignCenter)
        root.addStretch(1)
