"""Searchable checkable multi-select dropdown widget."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


class _MultiSelectPopup(QFrame):
    """Floating glass popup containing search box, Select All/Clear, and checkboxes."""

    selection_changed = Signal()

    def __init__(self, items: list[str], selected: set[str], parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("glassCardElevated")
        self.setMinimumWidth(290)
        self.setMaximumHeight(360)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        self._search = QLineEdit(self)
        self._search.setPlaceholderText("Filter categories...")
        self._search.textChanged.connect(self._apply_filter)
        root.addWidget(self._search)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        btn_all = QPushButton("Select All", self)
        btn_all.setProperty("variant", "chip")
        btn_all.clicked.connect(self.select_all)
        btn_none = QPushButton("Clear", self)
        btn_none.setProperty("variant", "chip")
        btn_none.clicked.connect(self.clear_all)
        actions.addWidget(btn_all)
        actions.addWidget(btn_none)
        actions.addStretch(1)
        root.addLayout(actions)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        holder = QWidget(scroll)
        self._list_lay = QVBoxLayout(holder)
        self._list_lay.setContentsMargins(4, 2, 4, 2)
        self._list_lay.setSpacing(4)

        self._checks: list[QCheckBox] = []
        for item in items:
            cb = QCheckBox(item, holder)
            cb.setChecked(item in selected)
            cb.toggled.connect(lambda _v: self.selection_changed.emit())
            self._checks.append(cb)
            self._list_lay.addWidget(cb)
        self._list_lay.addStretch(1)

        scroll.setWidget(holder)
        root.addWidget(scroll, 1)

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for cb in self._checks:
            cb.setVisible(not needle or needle in cb.text().lower())

    def get_selected(self) -> list[str]:
        return [cb.text() for cb in self._checks if cb.isChecked()]

    def select_all(self) -> None:
        for cb in self._checks:
            cb.blockSignals(True)
            cb.setChecked(True)
            cb.blockSignals(False)
        self.selection_changed.emit()

    def clear_all(self) -> None:
        for cb in self._checks:
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)
        self.selection_changed.emit()


class MultiSelectDropdown(QPushButton):
    """Darkmorphic trigger button backed by a searchable checkable popup."""

    selection_changed = Signal(list)

    def __init__(self, values: list[str], default_selected: list[str] | None = None, parent=None):
        super().__init__(parent)
        self._values = list(values)
        initial = set(values if default_selected is None else default_selected)
        self._popup = _MultiSelectPopup(self._values, initial, self)
        self._popup.selection_changed.connect(self._on_changed)

        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet("QPushButton { text-align: left; padding: 8px 12px; }")
        self.clicked.connect(self._open_popup)
        self._update_label()

    def _open_popup(self) -> None:
        self._popup.setMinimumWidth(max(260, self.width()))
        pos = self.mapToGlobal(QPoint(0, self.height() + 4))
        self._popup.move(pos)
        self._popup.show()

    def _on_changed(self) -> None:
        self._update_label()
        self.selection_changed.emit(self.get_selected())

    def _update_label(self) -> None:
        selected = self.get_selected()
        total = len(self._values)
        if not selected:
            self.setText("Select area types...  (0 selected)  ▾")
        elif len(selected) == total:
            self.setText(f"All Categories ({total}/{total})  ▾")
        elif len(selected) <= 2:
            self.setText(f"{', '.join(selected)}  ({len(selected)}/{total})  ▾")
        else:
            self.setText(f"{len(selected)} of {total} categories selected  ▾")

    def get_selected(self) -> list[str]:
        return self._popup.get_selected()

    def select_all(self) -> None:
        self._popup.select_all()

    def clear(self) -> None:
        self._popup.clear_all()
