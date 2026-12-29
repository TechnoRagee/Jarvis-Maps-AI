"""PySide6 Amenity Finder tab reusing utils.amenity_finder."""

from __future__ import annotations

import webbrowser
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, QThread, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ui.theme import ACCENT_CYAN_LIGHT, SUCCESS, TEXT_MUTED, svg_icon
from ui.widgets.card import GlassCard, KpiPill
from ui.widgets.eta_badge import EtaBadge
from ui.widgets.log_drawer import LogDrawer
from ui.widgets.multi_select import MultiSelectDropdown
from ui.widgets.toast import show_toast
from ui.workers import AmenitySearchWorker
from utils.amenity_finder import AMENITY_CATEGORIES


_COLS: list[tuple[str, str, int]] = [
    ("name", "Name", 180),
    ("amenity", "Amenity", 100),
    ("rating", "Rating", 58),
    ("phone", "Phone", 110),
    ("address", "Address", 200),
    ("opening_hours", "Hours", 115),
    ("latitude", "Lat", 82),
    ("longitude", "Lng", 82),
]


class _AmenityTableModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(_COLS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return _COLS[section][1]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        key = _COLS[index.column()][0]
        if role == Qt.DisplayRole:
            val = row.get(key)
            return "" if val is None else str(val)
        if role == Qt.TextAlignmentRole and key in ("amenity", "rating", "latitude", "longitude"):
            return Qt.AlignCenter
        return None

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def get_row(self, idx: int) -> dict[str, Any] | None:
        return self._rows[idx] if 0 <= idx < len(self._rows) else None

    def rows(self) -> list[dict[str, Any]]:
        return self._rows


class _AmenityProxy(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._query = ""

    def set_query(self, text: str) -> None:
        self._query = text.strip().lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        if not self._query:
            return True
        model = self.sourceModel()
        if not isinstance(model, _AmenityTableModel):
            return True
        row = model.get_row(source_row)
        if not row:
            return False
        hay = " ".join(str(row.get(k) or "") for k in ("name", "amenity", "address", "phone")).lower()
        return self._query in hay


class AmenityFinderTab(QWidget):
    """Discover categorized POIs with Auto Grid Search and Excel/KML export."""

    status_changed = Signal(str)
    busy_changed = Signal(bool, str)
    kpis_changed = Signal(list)
    log_message = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: AmenitySearchWorker | None = None
        self._last_amenities: list[str] = []
        self._last_area = ""
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        # Left control rail
        left_scroll = QScrollArea(splitter)
        left_scroll.setWidgetResizable(True)
        left_scroll.setMinimumWidth(270)
        left_scroll.setMaximumWidth(410)

        left_box = QWidget(left_scroll)
        left_lay = QVBoxLayout(left_box)
        left_lay.setContentsMargins(0, 0, 8, 0)
        left_lay.setSpacing(10)

        c_loc = GlassCard("Area & Level", "Use 'Area, District' for disambiguation", parent=left_box)
        self._area_input = QLineEdit(c_loc)
        self._area_input.setPlaceholderText("e.g. Dwarka, Delhi or Noida")
        self._area_input.returnPressed.connect(self._start)
        c_loc.body.addWidget(self._area_input)

        lvl_row = QHBoxLayout()
        lvl_row.setSpacing(8)
        lbl_lvl = QLabel("Level:", c_loc)
        lbl_lvl.setObjectName("mutedLabel")
        self._level_combo = QComboBox(c_loc)
        self._level_combo.addItems(["City", "District", "Locality", "State"])
        lvl_row.addWidget(lbl_lvl)
        lvl_row.addWidget(self._level_combo, 1)
        c_loc.body.addLayout(lvl_row)
        left_lay.addWidget(c_loc)

        c_cat = GlassCard("Category & Amenities", parent=left_box)
        self._cat_combo = QComboBox(c_cat)
        self._cat_combo.addItems(list(AMENITY_CATEGORIES.keys()))
        self._cat_combo.currentTextChanged.connect(self._on_category_changed)
        c_cat.body.addWidget(self._cat_combo)

        self._amenity_holder = QVBoxLayout()
        self._amenity_dropdown: MultiSelectDropdown | None = None
        c_cat.body.addLayout(self._amenity_holder)
        self._rebuild_amenity_dropdown(self._cat_combo.currentText())
        left_lay.addWidget(c_cat)

        c_opt = GlassCard("Search Options", parent=left_box)
        lim_row = QHBoxLayout()
        lbl_lim = QLabel("Result Limit:", c_opt)
        lbl_lim.setObjectName("mutedLabel")
        self._limit_input = QLineEdit("50", c_opt)
        self._limit_input.setMaximumWidth(95)
        lbl_grid = QLabel(">120 enables Auto Grid", c_opt)
        lbl_grid.setObjectName("hintLabel")
        lim_row.addWidget(lbl_lim)
        lim_row.addWidget(self._limit_input)
        lim_row.addWidget(lbl_grid, 1)
        c_opt.body.addLayout(lim_row)

        # Headless Mode is controlled globally in the unified top HeaderBar
        self._headless_cb = QCheckBox("Headless Mode", c_opt)
        self._headless_cb.setChecked(True)
        self._headless_cb.hide()
        lbl_hl = QLabel("Headless Mode is controlled from the top header bar.", c_opt)
        lbl_hl.setObjectName("hintLabel")
        lbl_hl.setWordWrap(True)
        c_opt.body.addWidget(lbl_hl)
        left_lay.addWidget(c_opt)

        left_lay.addStretch(1)
        left_scroll.setWidget(left_box)

        # Right results panel
        right = QWidget(splitter)
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(10, 0, 0, 0)
        right_lay.setSpacing(10)

        # Keep hidden KPI pills for compatibility; live KPIs display in the unified HeaderBar
        self._kpi_total = KpiPill("Amenities Found", "0", "#f8fafc", right)
        self._kpi_phones = KpiPill("With Phone", "0", SUCCESS, right)
        self._kpi_rated = KpiPill("With Rating", "0", ACCENT_CYAN_LIGHT, right)
        for p in (self._kpi_total, self._kpi_phones, self._kpi_rated):
            p.hide()

        tbl_card = GlassCard(parent=right)
        tbl_card.body.setContentsMargins(14, 12, 14, 12)
        tbl_card.body.setSpacing(8)

        # Full-width live filter bar above wide table
        self._filter_in = QLineEdit(tbl_card)
        self._filter_in.setPlaceholderText("Live filter by name, amenity, phone, or address...")
        self._filter_in.textChanged.connect(lambda t: self._proxy.set_query(t))
        tbl_card.body.addWidget(self._filter_in)

        self._progress = QProgressBar(tbl_card)
        self._progress.setValue(0)
        self._progress.hide()
        tbl_card.body.addWidget(self._progress)

        self._model = _AmenityTableModel(self)
        self._proxy = _AmenityProxy(self)
        self._proxy.setSourceModel(self._model)

        self._table = QTableView(tbl_card)
        self._table.setModel(self._proxy)
        self._table.setAlternatingRowColors(True)
        self._table.setSortingEnabled(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._context_menu)
        for i, (_k, _lbl, w) in enumerate(_COLS):
            self._table.setColumnWidth(i, w)
        QShortcut(QKeySequence.Copy, self._table, self._copy_selected)
        tbl_card.body.addWidget(self._table, 1)
        right_lay.addWidget(tbl_card, 1)

        # Single docked Studio Log drawer is owned by MainWindow
        self._log_drawer = LogDrawer("Amenity Finder Log", right)
        self._log_drawer.hide()

        splitter.addWidget(left_scroll)
        splitter.addWidget(right)
        splitter.setSizes([290, 960])
        outer.addWidget(splitter, 1)

        # Bottom action bar
        bar = QFrame(self)
        bar.setObjectName("statusBar")
        b_lay = QHBoxLayout(bar)
        b_lay.setContentsMargins(12, 6, 12, 6)
        b_lay.setSpacing(8)

        self._btn_search = QPushButton("  Search Amenities", bar)
        self._btn_search.setIcon(svg_icon("play", "#FFFFFF", 13))
        self._btn_search.setProperty("variant", "primary")
        self._btn_search.setCursor(Qt.PointingHandCursor)
        self._btn_search.clicked.connect(self._start)

        self._btn_stop = QPushButton("  Stop", bar)
        self._btn_stop.setIcon(svg_icon("stop", "#FCA5A5", 13))
        self._btn_stop.setProperty("variant", "danger")
        self._btn_stop.setDisabled(True)
        self._btn_stop.clicked.connect(self._stop)

        self._btn_excel = QPushButton("  Export Excel", bar)
        self._btn_excel.setIcon(svg_icon("download", TEXT_MUTED, 13))
        self._btn_excel.setDisabled(True)
        self._btn_excel.clicked.connect(self._export_excel)

        self._btn_kml = QPushButton("  Export KML", bar)
        self._btn_kml.setIcon(svg_icon("download", TEXT_MUTED, 13))
        self._btn_kml.setDisabled(True)
        self._btn_kml.clicked.connect(self._export_kml)

        self._eta_badge = EtaBadge(bar)
        b_lay.addWidget(self._btn_search)
        b_lay.addWidget(self._btn_stop)
        b_lay.addWidget(self._eta_badge)
        b_lay.addStretch(1)
        b_lay.addWidget(self._btn_excel)
        b_lay.addWidget(self._btn_kml)
        outer.addWidget(bar)

    def _rebuild_amenity_dropdown(self, category: str) -> None:
        if self._amenity_dropdown is not None:
            self._amenity_holder.removeWidget(self._amenity_dropdown)
            self._amenity_dropdown.deleteLater()
        items = list(AMENITY_CATEGORIES.get(category, []))
        defaults = items[:1] if items else []
        self._amenity_dropdown = MultiSelectDropdown(items, defaults, self)
        self._amenity_holder.addWidget(self._amenity_dropdown)

    def _on_category_changed(self, category: str) -> None:
        self._rebuild_amenity_dropdown(category)

    def _start(self) -> None:
        area = self._area_input.text().strip()
        if not area:
            QMessageBox.warning(self, "Area Required", "Please enter an area or city name.")
            return
        amenities = self._amenity_dropdown.get_selected() if self._amenity_dropdown else []
        if not amenities:
            QMessageBox.warning(self, "Amenity Required", "Select at least one amenity type.")
            return
        try:
            limit = max(1, int(self._limit_input.text().strip()))
        except ValueError:
            QMessageBox.warning(self, "Invalid Limit", "Please enter a valid positive number.")
            return

        self._model.set_rows([])
        self._update_kpis()
        self._btn_search.setDisabled(True)
        self._btn_stop.setDisabled(False)
        self._btn_excel.setDisabled(True)
        self._btn_kml.setDisabled(True)
        self._progress.setRange(0, len(amenities))
        self._progress.setValue(0)
        self._progress.show()
        self._eta_badge.start(len(amenities), "Amenities")
        self.busy_changed.emit(True, f"Searching 0/{len(amenities)}...")
        self.status_changed.emit(f"Searching amenities in {area}...")

        self._thread = QThread(self)
        self._worker = AmenitySearchWorker(
            amenities=amenities,
            area=area,
            level=self._level_combo.currentText(),
            limit=limit,
            headless=self._headless_cb.isChecked(),
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.log_message.connect(self.log_message.emit)
        self._worker.progress.connect(
            lambda d, t: (
                self._progress.setValue(d),
                self._eta_badge.update_progress(d, t, "Amenities"),
                self.busy_changed.emit(True, f"Searching {d}/{t}..."),
            )
        )
        self._worker.results_ready.connect(self._on_results)
        self._worker.finished.connect(self._on_finished)
        self._worker.finished.connect(self._thread.quit)
        self._thread.start()

    def _stop(self) -> None:
        if self._worker:
            self._worker.stop()
        self._btn_stop.setDisabled(True)

    def current_kpis(self) -> list[tuple[str, str, str]]:
        rows = self._model.rows()
        return [
            ("Amenities Found", str(len(rows)), "#F1F5F9"),
            ("With Phone", str(sum(1 for r in rows if r.get("phone"))), SUCCESS),
            ("With Rating", str(sum(1 for r in rows if r.get("rating"))), ACCENT_CYAN_LIGHT),
        ]

    def _on_results(self, results: list[dict[str, Any]], amenities: list[str], area: str) -> None:
        self._last_amenities = list(amenities)
        self._last_area = area
        self._model.set_rows(results)
        self._update_kpis()
        has_rows = bool(results)
        self._btn_excel.setEnabled(has_rows)
        self._btn_kml.setEnabled(has_rows)

    def _on_finished(self, stopped: bool, count: int) -> None:
        self._progress.hide()
        self._btn_search.setDisabled(False)
        self._btn_stop.setDisabled(True)
        self.busy_changed.emit(False, "")
        self._eta_badge.finish("Stopped" if stopped else "Done")
        msg = f"{'Stopped' if stopped else 'Finished'}: {count} amenities found"
        self.status_changed.emit(msg)
        show_toast(self.window(), msg, "warning" if stopped else "success")

    def _update_kpis(self) -> None:
        rows = self._model.rows()
        self._kpi_total.set_value(len(rows))
        self._kpi_phones.set_value(sum(1 for r in rows if r.get("phone")))
        self._kpi_rated.set_value(sum(1 for r in rows if r.get("rating")))
        self.kpis_changed.emit(self.current_kpis())

    def _copy_selected(self) -> None:
        sm = self._table.selectionModel()
        if not sm:
            return
        lines = []
        for proxy_idx in sm.selectedRows():
            r = self._model.get_row(self._proxy.mapToSource(proxy_idx).row())
            if r:
                lines.append("\t".join(str(r.get(k) or "") for k, _l, _w in _COLS))
        if lines:
            QGuiApplication.clipboard().setText("\n".join(lines))
            show_toast(self.window(), f"Copied {len(lines)} row(s)", "info")

    def _context_menu(self, pos) -> None:
        sm = self._table.selectionModel()
        if not sm or not sm.selectedRows():
            return
        r = self._model.get_row(self._proxy.mapToSource(sm.selectedRows()[0].row()).row())
        if not r:
            return
        menu = QMenu(self)
        lat, lng = r.get("latitude"), r.get("longitude")
        url = f"https://www.google.com/maps/search/?api=1&query={lat},{lng}" if (lat and lng) else ""
        act_open = menu.addAction("🌐  Open in Google Maps")
        act_open.setEnabled(bool(url))
        act_copy = menu.addAction("📋  Copy Selected")
        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == act_open and url:
            webbrowser.open(url)
        elif chosen == act_copy:
            self._copy_selected()

    def _export_excel(self) -> None:
        rows = self._model.rows()
        if not rows:
            return
        from utils.amenity_finder import save_amenities_to_excel
        from utils.excel_handler import get_user_downloads_dir

        path, _ = QFileDialog.getSaveFileName(self, "Save Excel", get_user_downloads_dir(), "Excel Workbook (*.xlsx)")
        if not path:
            return
        try:
            amenity_part = "_".join(self._last_amenities[:3]) or "amenities"
            save_amenities_to_excel(rows, amenity_part, self._last_area, path)
            show_toast(self.window(), "Amenities exported to Excel", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _export_kml(self) -> None:
        rows = self._model.rows()
        if not rows:
            return
        from utils.amenity_finder import save_amenities_to_kml
        from utils.excel_handler import get_user_downloads_dir

        path, _ = QFileDialog.getSaveFileName(self, "Save KML", get_user_downloads_dir(), "KML File (*.kml)")
        if not path:
            return
        try:
            amenity_part = "_".join(self._last_amenities[:3]) or "amenities"
            save_amenities_to_kml(rows, amenity_part, self._last_area, path)
            show_toast(self.window(), "Amenities exported to KML", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))
