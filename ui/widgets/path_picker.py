"""Reusable PathDisplayEdit widget with middle ellipsis, tooltip, copy, and Browse."""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontMetrics, QGuiApplication
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QPushButton, QWidget

from ui.theme import FONT_MONO, TEXT_MUTED, svg_icon


class PathDisplayEdit(QWidget):
    """Displays long file/folder paths cleanly with ElideMiddle + hover tooltip + copy + browse."""

    path_changed = Signal(str)

    def __init__(
        self,
        initial_path: str = "",
        *,
        mode: str = "dir",
        dialog_title: str = "Select Folder",
        file_filter: str = "All Files (*.*)",
        parent=None,
    ):
        super().__init__(parent)
        self._path = str(initial_path or "")
        self._mode = mode
        self._title = dialog_title
        self._filter = file_filter

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self._lbl = QLabel(self)
        self._lbl.setStyleSheet(
            f"background-color: #0E1420; border: 1px solid #243044; border-radius: 8px; "
            f"padding: 5px 10px; font-family: '{FONT_MONO}', 'Consolas'; font-size: 10px; color: #CBD5E1;"
        )
        self._lbl.setMinimumWidth(120)
        lay.addWidget(self._lbl, 1)

        btn_copy = QPushButton(self)
        btn_copy.setIcon(svg_icon("copy", TEXT_MUTED, 13))
        btn_copy.setFixedSize(28, 28)
        btn_copy.setToolTip("Copy full path")
        btn_copy.setCursor(Qt.PointingHandCursor)
        btn_copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self._path))
        lay.addWidget(btn_copy)

        btn_browse = QPushButton("Browse", self)
        btn_browse.setIcon(svg_icon("folder", TEXT_MUTED, 13))
        btn_browse.setProperty("variant", "chip")
        btn_browse.setCursor(Qt.PointingHandCursor)
        btn_browse.clicked.connect(self._browse)
        lay.addWidget(btn_browse)

        self._refresh_elide()

    def path(self) -> str:
        return self._path

    def text(self) -> str:
        return self._path

    def set_path(self, path: str) -> None:
        self._path = str(path or "")
        self._refresh_elide()
        self.path_changed.emit(self._path)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._refresh_elide()

    def _refresh_elide(self) -> None:
        self._lbl.setToolTip(self._path)
        avail = max(80, self._lbl.width() - 22)
        fm = QFontMetrics(self._lbl.font())
        self._lbl.setText(fm.elidedText(self._path, Qt.TextElideMode.ElideMiddle, avail))

    def _browse(self) -> None:
        start = self._path if (self._path and os.path.exists(self._path)) else ""
        if self._mode == "dir":
            chosen = QFileDialog.getExistingDirectory(self, self._title, start)
        else:
            chosen, _ = QFileDialog.getOpenFileName(self, self._title, start, self._filter)
        if chosen:
            self.set_path(chosen)
