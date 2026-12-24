"""Docked full-width collapsible bottom log drawer (30px collapsed height)."""

from __future__ import annotations

import html
import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from ui.theme import DANGER, SUCCESS, TEXT_MUTED, WARNING, svg_icon

_LEVEL_COLOR = {
    "info": "#38BDF8",
    "success": SUCCESS,
    "warn": WARNING,
    "warning": WARNING,
    "error": DANGER,
    "normal": "#CBD5E1",
}


class LogDrawer(QFrame):
    """Docked bottom log drawer with level filtering, warn/error badge, Copy, and Clear."""

    def __init__(self, title: str = "Activity Log", parent=None):
        super().__init__(parent)
        self.setObjectName("logDrawer")
        self._expanded = False
        self._entries: list[tuple[str, str, str]] = []  # (ts, level, text)
        self._warn_count = 0
        self._err_count = 0
        self._filter = "all"
        self._title = title

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 0, 12, 0)
        root.setSpacing(0)

        bar = QFrame(self)
        bar.setFixedHeight(34)
        b_lay = QHBoxLayout(bar)
        b_lay.setContentsMargins(0, 2, 0, 2)
        b_lay.setSpacing(8)

        self._dot = QLabel("●", bar)
        self._dot.setStyleSheet(f"color: {SUCCESS}; font-size: 9px;")
        b_lay.addWidget(self._dot)

        self._toggle_btn = QPushButton(f"  {title}", bar)
        self._toggle_btn.setIcon(svg_icon("chevron_up", TEXT_MUTED, 12))
        self._toggle_btn.setProperty("variant", "ghost")
        self._toggle_btn.setCursor(Qt.PointingHandCursor)
        self._toggle_btn.clicked.connect(self.toggle)
        b_lay.addWidget(self._toggle_btn)

        self._badge = QLabel("", bar)
        self._badge.setStyleSheet("font-size: 9px; font-weight: 700; padding: 1px 6px; border-radius: 7px;")
        self._badge.hide()
        b_lay.addWidget(self._badge)

        self._last_msg = QLabel("Ready", bar)
        self._last_msg.setStyleSheet("color: #64748B; font-family: 'Cascadia Mono','Consolas'; font-size: 10px;")
        b_lay.addWidget(self._last_msg, 1)

        # Level filters (visible when expanded)
        self._filter_bar = QFrame(bar)
        fl = QHBoxLayout(self._filter_bar)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(4)
        self._filter_grp = QButtonGroup(self)
        for lbl, key in (("All", "all"), ("Warn", "warn"), ("Error", "error")):
            cb = QPushButton(lbl, self._filter_bar)
            cb.setProperty("variant", "chip")
            cb.setCheckable(True)
            if key == "all":
                cb.setChecked(True)
            cb.clicked.connect(lambda _c=False, k=key: self._set_filter(k))
            self._filter_grp.addButton(cb)
            fl.addWidget(cb)
        self._filter_bar.hide()
        b_lay.addWidget(self._filter_bar)

        btn_copy = QPushButton("Copy", bar)
        btn_copy.setProperty("variant", "ghost")
        btn_copy.clicked.connect(self._copy_logs)
        btn_clear = QPushButton("Clear", bar)
        btn_clear.setProperty("variant", "ghost")
        btn_clear.clicked.connect(self.clear)
        b_lay.addWidget(btn_copy)
        b_lay.addWidget(btn_clear)
        root.addWidget(bar)

        self._view = QPlainTextEdit(self)
        self._view.setObjectName("logView")
        self._view.setReadOnly(True)
        self._view.setMaximumBlockCount(3000)
        self._view.setFixedHeight(190)
        self._view.hide()
        root.addWidget(self._view)

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self._view.setVisible(expanded)
        self._filter_bar.setVisible(expanded)
        self._toggle_btn.setIcon(svg_icon("chevron_down" if expanded else "chevron_up", TEXT_MUTED, 12))

    def _set_filter(self, key: str) -> None:
        self._filter = key
        self._render_all()

    def _matches(self, level: str) -> bool:
        lv = level.lower()
        if self._filter == "warn":
            return lv in ("warn", "warning", "error")
        if self._filter == "error":
            return lv == "error"
        return True

    def _render_all(self) -> None:
        self._view.clear()
        for ts, level, text in self._entries:
            if self._matches(level):
                self._append_html_line(ts, level, text)

    def _append_html_line(self, ts: str, level: str, text: str) -> None:
        color = _LEVEL_COLOR.get(level.lower(), _LEVEL_COLOR["normal"])
        self._view.appendHtml(
            f'<span style="color:#475569;">[{ts}]</span> '
            f'<span style="color:{color};">{html.escape(text)}</span>'
        )

    def append_log(self, message: str, level: str = "normal") -> None:
        text = str(message or "").strip()
        if not text:
            return
        lv = level.lower()
        ts = time.strftime("%H:%M:%S")
        self._entries.append((ts, lv, text))
        if lv in ("warn", "warning"):
            self._warn_count += 1
        elif lv == "error":
            self._err_count += 1
        self._update_badge()
        if self._matches(lv):
            self._append_html_line(ts, lv, text)
        short = text if len(text) <= 95 else text[:92] + "..."
        self._last_msg.setText(short)
        self._dot.setStyleSheet(f"color: {_LEVEL_COLOR.get(lv, SUCCESS)}; font-size: 9px;")

    def _update_badge(self) -> None:
        if self._err_count:
            self._badge.setText(f"{self._err_count} err · {self._warn_count} warn")
            self._badge.setStyleSheet(
                "color:#FCA5A5; background:rgba(239,68,68,0.16); border:1px solid #EF4444; "
                "font-size:9px; font-weight:700; padding:1px 6px; border-radius:7px;"
            )
            self._badge.show()
        elif self._warn_count:
            self._badge.setText(f"{self._warn_count} warn")
            self._badge.setStyleSheet(
                "color:#FCD34D; background:rgba(245,158,11,0.16); border:1px solid #F59E0B; "
                "font-size:9px; font-weight:700; padding:1px 6px; border-radius:7px;"
            )
            self._badge.show()
        else:
            self._badge.hide()

    def clear(self) -> None:
        self._entries.clear()
        self._warn_count = 0
        self._err_count = 0
        self._view.clear()
        self._badge.hide()
        self._last_msg.setText("Cleared")
        self._dot.setStyleSheet(f"color: {SUCCESS}; font-size: 9px;")

    def _copy_logs(self) -> None:
        QGuiApplication.clipboard().setText(self._view.toPlainText())
