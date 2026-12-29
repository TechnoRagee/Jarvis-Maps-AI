"""PySide6 Area Explorer tab with QTableView, proxy filter/sort, live enrichment, and log drawer."""

from __future__ import annotations

import webbrowser
from typing import Any

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QSortFilterProxyModel,
    Qt,
    QThread,
    Signal,
)
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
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
    QRadioButton,
    QScrollArea,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ui.theme import ACCENT_CYAN_LIGHT, AREA_TYPES, DANGER, SUCCESS, WARNING
from ui.widgets.card import GlassCard, KpiPill
from ui.widgets.eta_badge import EtaBadge
from ui.widgets.log_drawer import LogDrawer
from ui.widgets.multi_select import MultiSelectDropdown
from ui.widgets.toast import show_toast
from ui.workers import AreaSearchWorker, EnrichmentBridge


COLUMNS: list[tuple[str, str, int]] = [
    ("display_name", "Display Name", 210),
    ("parent_area", "Parent Area", 155),
    ("district", "District", 130),
    ("type", "Type", 105),
    ("polygon_status", "Polygon Status", 118),
    ("geometry_type", "Geometry", 88),
    ("postal_code", "PIN", 76),
    ("enrichment_status", "Enrichment", 100),
    ("latitude", "Latitude", 92),
    ("longitude", "Longitude", 92),
]

_STATUS_STYLE = {
    "FOUND": ("#34d399", "rgba(16, 185, 129, 0.14)"),
    "COMPLETE": ("#34d399", "rgba(16, 185, 129, 0.14)"),
    "NEEDS_RETRY": ("#fbbf24", "rgba(245, 158, 11, 0.14)"),
    "PENDING": ("#7dd3fc", "rgba(56, 189, 248, 0.14)"),
    "STOPPED": ("#fbbf24", "rgba(245, 158, 11, 0.14)"),
    "SKIPPED_LIMIT": ("#fbbf24", "rgba(245, 158, 11, 0.14)"),
    "FAILED": ("#f87171", "rgba(239, 68, 68, 0.15)"),
    "NOT_FOUND": ("#94a3b8", "rgba(148, 163, 184, 0.10)"),
}


class AreaTableModel(QAbstractTableModel):
    """Virtualized table model backing thousands of Area Explorer rows smoothly."""

    def __init__(self, rows: list[dict[str, Any]] | None = None, parent=None):
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = list(rows or [])

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return COLUMNS[section][1]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        key = COLUMNS[index.column()][0]

        if role == Qt.DisplayRole:
            if key == "display_name":
                return str(row.get("display_name") or row.get("name") or "")
            if key == "parent_area":
                # Keep blank parent_area blank (never fabricate the city name)
                return str(row.get("parent_area") or "")
            if key == "type":
                return str(row.get("type") or row.get("display_type") or "Area")
            val = row.get(key)
            return "" if val is None else str(val)

        if role == Qt.ForegroundRole and key in ("polygon_status", "enrichment_status"):
            status = str(row.get(key) or "").upper()
            if status in _STATUS_STYLE:
                return QColor(_STATUS_STYLE[status][0])

        if role == Qt.BackgroundRole and key in ("polygon_status", "enrichment_status"):
            status = str(row.get(key) or "").upper()
            if status in _STATUS_STYLE:
                bg = _STATUS_STYLE[status][1]
                # parse rgba(r, g, b, a)
                parts = bg[5:-1].split(",")
                return QColor(int(parts[0]), int(parts[1]), int(parts[2]), int(float(parts[3]) * 255))

        if role == Qt.TextAlignmentRole:
            if key in ("polygon_status", "geometry_type", "postal_code", "enrichment_status", "latitude", "longitude"):
                return Qt.AlignCenter
            return Qt.AlignLeft | Qt.AlignVCenter

        if role == Qt.UserRole:
            return row

        return None

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def get_row(self, row_idx: int) -> dict[str, Any] | None:
        if 0 <= row_idx < len(self._rows):
            return self._rows[row_idx]
        return None

    def rows(self) -> list[dict[str, Any]]:
        return self._rows

    def notify_rows_changed(self, uids: set[str] | None = None) -> None:
        if not self._rows:
            return
        if uids is None:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(COLUMNS) - 1))
            return
        for idx, row in enumerate(self._rows):
            if row.get("unique_id") in uids:
                self.dataChanged.emit(self.index(idx, 0), self.index(idx, len(COLUMNS) - 1))


class AreaFilterProxyModel(QSortFilterProxyModel):
    """Fast client-side search + polygon status filter for AreaTableModel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._status_filter = "all"
        self._query = ""
        self.setFilterCaseSensitivity(Qt.CaseInsensitive)

    def set_status_filter(self, mode: str) -> None:
        self._status_filter = mode
        self.invalidateFilter()

    def set_search_query(self, query: str) -> None:
        self._query = query.strip().lower()
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, AreaTableModel):
            return True
        row = model.get_row(source_row)
        if not row:
            return False

        status = str(row.get("polygon_status") or "NOT_FOUND").upper()
        if self._status_filter == "found" and status != "FOUND":
            return False
        if self._status_filter == "retry" and status != "NEEDS_RETRY":
            return False
        if self._status_filter == "none" and status != "NOT_FOUND":
            return False

        if self._query:
            haystack = " ".join(
                str(row.get(k) or "")
                for k in ("display_name", "name", "parent_area", "district", "type", "display_type", "postal_code")
            ).lower()
            return self._query in haystack

        return True


class AreaExplorerTab(QWidget):
    """Milestone 1 flagship tab: Area Explorer with modern GIS dashboard layout."""

    send_to_tracer = Signal(list)
    status_changed = Signal(str)
    busy_changed = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._results: list[dict[str, Any]] = []
        self._last_city = ""
        self._search_thread: QThread | None = None
        self._search_worker: AreaSearchWorker | None = None
        self._search_running = False
        self._enrich_bridge: EnrichmentBridge | None = None
        self._enrich_gen = 0

        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        # ── Left Control Rail ────────────────────────────────────────────────
        left_scroll = QScrollArea(splitter)
        left_scroll.setWidgetResizable(True)
        left_scroll.setMinimumWidth(270)
        left_scroll.setMaximumWidth(410)

        left_container = QWidget(left_scroll)
        left_lay = QVBoxLayout(left_container)
        left_lay.setContentsMargins(0, 0, 8, 0)
        left_lay.setSpacing(10)

        # Card 1: Search By
        c_mode = GlassCard("🔎  Search By", "Choose geographic parameter type", parent=left_container)
        self._mode_group = QButtonGroup(self)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self._mode_buttons: dict[str, QRadioButton] = {}
        for idx, label in enumerate(("City", "District", "State", "Locality", "Pincode")):
            rb = QRadioButton(label, c_mode)
            if idx == 0:
                rb.setChecked(True)
            rb.toggled.connect(self._on_mode_changed)
            self._mode_group.addButton(rb)
            self._mode_buttons[label] = rb
            mode_row.addWidget(rb)
        c_mode.body.addLayout(mode_row)
        left_lay.addWidget(c_mode)

        # Card 2: Location & Confinement
        c_loc = GlassCard("📍  Target Location", parent=left_container)
        self._loc_input = QLineEdit(c_loc)
        self._loc_input.setPlaceholderText("e.g. Delhi, Mumbai, Bengaluru")
        self._loc_input.returnPressed.connect(self._start_search)
        c_loc.body.addWidget(self._loc_input)

        self._state_row = QWidget(c_loc)
        sr_lay = QHBoxLayout(self._state_row)
        sr_lay.setContentsMargins(0, 2, 0, 0)
        sr_lay.setSpacing(8)
        lbl_sc = QLabel("State Code:", self._state_row)
        lbl_sc.setObjectName("mutedLabel")
        self._state_input = QLineEdit(self._state_row)
        self._state_input.setPlaceholderText("DL, UP, MH...")
        self._state_input.setMaximumWidth(95)
        lbl_hint = QLabel("e.g. DL  UP  MH  RJ  KA", self._state_row)
        lbl_hint.setObjectName("hintLabel")
        sr_lay.addWidget(lbl_sc)
        sr_lay.addWidget(self._state_input)
        sr_lay.addWidget(lbl_hint, 1)
        c_loc.body.addWidget(self._state_row)

        self._loc_extra = QWidget(c_loc)
        le_lay = QHBoxLayout(self._loc_extra)
        le_lay.setContentsMargins(0, 2, 0, 0)
        le_lay.setSpacing(8)
        self._loc_district_input = QLineEdit(self._loc_extra)
        self._loc_district_input.setPlaceholderText("District (e.g. South West Delhi)")
        self._loc_state_input = QLineEdit(self._loc_extra)
        self._loc_state_input.setPlaceholderText("State (DL)")
        self._loc_state_input.setMaximumWidth(80)
        le_lay.addWidget(self._loc_district_input, 1)
        le_lay.addWidget(self._loc_state_input)
        self._loc_extra.hide()
        c_loc.body.addWidget(self._loc_extra)

        self._strict_cb = QCheckBox("Strict Boundary Confinement", c_loc)
        self._strict_cb.setChecked(True)
        c_loc.body.addWidget(self._strict_cb)

        presets = [
            ("Whole India", "India", "City", ""),
            ("Delhi (DL)", "Delhi", "City", "DL"),
            ("South Delhi", "South Delhi", "District", "DL"),
            ("Mumbai", "Mumbai", "City", "MH"),
            ("Bengaluru", "Bengaluru", "City", "KA"),
            ("Jaipur", "Jaipur", "City", "RJ"),
            ("Lucknow", "Lucknow", "City", "UP"),
            ("Pune", "Pune", "City", "MH"),
        ]
        p_row1 = QHBoxLayout()
        p_row1.setSpacing(5)
        p_row2 = QHBoxLayout()
        p_row2.setSpacing(5)
        for i, (lbl, loc, stype, sc) in enumerate(presets):
            chip = QPushButton(lbl, c_loc)
            chip.setProperty("variant", "chip")
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(lambda _c=False, a=loc, b=stype, c=sc: self._apply_preset(a, b, c))
            (p_row1 if i < 4 else p_row2).addWidget(chip)
        c_loc.body.addLayout(p_row1)
        c_loc.body.addLayout(p_row2)
        left_lay.addWidget(c_loc)

        # Card 3: Area Types
        c_types = GlassCard("📂  Area Types", "Select one or multiple categories", parent=left_container)
        self._type_dropdown = MultiSelectDropdown(AREA_TYPES, AREA_TYPES, c_types)
        c_types.body.addWidget(self._type_dropdown)

        t_btns = QHBoxLayout()
        t_btns.setSpacing(6)
        btn_full = QPushButton("Full City Data", c_types)
        btn_full.setProperty("variant", "chip")
        btn_full.clicked.connect(self._select_full_city)
        btn_all = QPushButton("Select All", c_types)
        btn_all.setProperty("variant", "chip")
        btn_all.clicked.connect(self._type_dropdown.select_all)
        btn_clr = QPushButton("Clear", c_types)
        btn_clr.setProperty("variant", "chip")
        btn_clr.clicked.connect(self._type_dropdown.clear)
        t_btns.addWidget(btn_full)
        t_btns.addWidget(btn_all)
        t_btns.addWidget(btn_clr)
        t_btns.addStretch(1)
        c_types.body.addLayout(t_btns)
        left_lay.addWidget(c_types)

        # Card 4: Result Limit
        c_limit = GlassCard("🔢  Result Limit", parent=left_container)
        self._max_cb = QCheckBox("Fetch Maximum (All areas in target)", c_limit)
        self._max_cb.setChecked(True)
        self._max_cb.toggled.connect(self._on_max_toggled)
        c_limit.body.addWidget(self._max_cb)

        self._limit_input = QLineEdit("5000", c_limit)
        self._limit_input.setDisabled(True)
        c_limit.body.addWidget(self._limit_input)

        lim_row = QHBoxLayout()
        lim_row.setSpacing(5)
        for lbl, val in (("250", 250), ("500", 500), ("1000", 1000), ("5000", 5000), ("Max", "max")):
            b = QPushButton(lbl, c_limit)
            b.setProperty("variant", "chip")
            b.clicked.connect(lambda _c=False, v=val: self._set_limit(v))
            lim_row.addWidget(b)
        c_limit.body.addLayout(lim_row)
        left_lay.addWidget(c_limit)

        # Card 5: Data Source Engine
        c_engine = GlassCard("🌐  Data Source Engine", parent=left_container)
        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        self._source_group = QButtonGroup(self)
        self._source_radios: dict[str, QRadioButton] = {}
        for key, lbl in (("hybrid", "Hybrid"), ("google_maps", "Google Maps"), ("osm", "OSM")):
            rb = QRadioButton(lbl, c_engine)
            if key == "hybrid":
                rb.setChecked(True)
            self._source_group.addButton(rb)
            self._source_radios[key] = rb
            src_row.addWidget(rb)
        c_engine.body.addLayout(src_row)

        self._headless_cb = QCheckBox("Headless Mode (silent background browser)", c_engine)
        self._headless_cb.setChecked(True)
        c_engine.body.addWidget(self._headless_cb)

        self._pin_cb = QCheckBox("Also look up PIN codes (slower, opt-in)", c_engine)
        self._pin_cb.setChecked(False)
        self._pin_cb.toggled.connect(lambda _v: self._refresh_resume_btn())
        c_engine.body.addWidget(self._pin_cb)

        self._fresh_cb = QCheckBox("Force fresh re-fetch (ignore cached tiles)", c_engine)
        self._fresh_cb.setChecked(False)
        self._fresh_cb.setToolTip(
            "Re-queries OpenStreetMap instead of reusing previously saved tiles in jarvis_maps.db. "
            "Use this if a previous run was incomplete or missing categories like ward/society/village."
        )
        c_engine.body.addWidget(self._fresh_cb)

        self._hybrid_gmaps_cb = QCheckBox("Always include Google Maps in Hybrid", c_engine)
        self._hybrid_gmaps_cb.setChecked(False)
        self._hybrid_gmaps_cb.setToolTip(
            "Runs Google Maps discovery and merges it with OpenStreetMap even when OSM already returns 25+ areas. "
            "Slower, but captures Google-only colonies, RWA blocks, DDA pockets, and societies."
        )
        c_engine.body.addWidget(self._hybrid_gmaps_cb)

        self._district_sweep_cb = QCheckBox("Deep District Sweep (Google Maps per district)", c_engine)
        self._district_sweep_cb.setChecked(False)
        self._district_sweep_cb.setToolTip(
            "Loops Google Maps across every verified district boundary in the state (e.g. all 13 Delhi districts) "
            "so each district gets its own fresh result cap. Merged and deduplicated automatically."
        )
        c_engine.body.addWidget(self._district_sweep_cb)
        left_lay.addWidget(c_engine)

        left_lay.addStretch(1)
        left_scroll.setWidget(left_container)

        # ── Right Results Workspace ──────────────────────────────────────────
        right_panel = QWidget(splitter)
        right_lay = QVBoxLayout(right_panel)
        right_lay.setContentsMargins(10, 0, 0, 0)
        right_lay.setSpacing(10)

        # KPI Summary Strip
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self._kpi_total = KpiPill("Total Areas", "0", "#f8fafc", right_panel)
        self._kpi_found = KpiPill("Polygons Found", "0", SUCCESS, right_panel)
        self._kpi_retry = KpiPill("Needs Retry", "0", WARNING, right_panel)
        self._kpi_none = KpiPill("Points Only", "0", "#94a3b8", right_panel)
        self._kpi_pending = KpiPill("Pending Lookups", "0", ACCENT_CYAN_LIGHT, right_panel)
        for pill in (self._kpi_total, self._kpi_found, self._kpi_retry, self._kpi_none, self._kpi_pending):
            kpi_row.addWidget(pill)
        kpi_row.addStretch(1)
        right_lay.addLayout(kpi_row)

        # Table Glass Card
        table_card = GlassCard(parent=right_panel)
        table_card.body.setContentsMargins(14, 12, 14, 12)
        table_card.body.setSpacing(8)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(8)
        self._table_search = QLineEdit(table_card)
        self._table_search.setPlaceholderText("Live filter by name, parent, district, type, or PIN...")
        self._table_search.textChanged.connect(self._on_filter_text_changed)
        filter_bar.addWidget(self._table_search, 1)

        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        for lbl, mode in (("All", "all"), ("FOUND", "found"), ("NEEDS_RETRY", "retry"), ("NOT_FOUND", "none")):
            chip = QPushButton(lbl, table_card)
            chip.setProperty("variant", "chip")
            chip.setCheckable(True)
            chip.setCursor(Qt.PointingHandCursor)
            if mode == "all":
                chip.setChecked(True)
            chip.clicked.connect(lambda _c=False, m=mode: self._on_status_filter(m))
            self._filter_group.addButton(chip)
            filter_bar.addWidget(chip)

        self._shown_lbl = QLabel("0 shown", table_card)
        self._shown_lbl.setObjectName("hintLabel")
        filter_bar.addWidget(self._shown_lbl)
        table_card.body.addLayout(filter_bar)

        self._progress = QProgressBar(table_card)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.hide()
        table_card.body.addWidget(self._progress)

        self._model = AreaTableModel([], self)
        self._proxy = AreaFilterProxyModel(self)
        self._proxy.setSourceModel(self._model)

        self._table = QTableView(table_card)
        self._table.setModel(self._proxy)
        self._table.setAlternatingRowColors(True)
        self._table.setSortingEnabled(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(30)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self._table.setContextMenuPolicy(Qt.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._open_context_menu)
        for col_idx, (_k, _lbl, width) in enumerate(COLUMNS):
            self._table.setColumnWidth(col_idx, width)

        QShortcut(QKeySequence.Copy, self._table, self._copy_selected_rows)
        table_card.body.addWidget(self._table, 1)

        right_lay.addWidget(table_card, 1)

        # Collapsible Log Drawer
        self._log_drawer = LogDrawer("Area Explorer Log", right_panel)
        right_lay.addWidget(self._log_drawer)

        splitter.addWidget(left_scroll)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([360, 900])
        outer.addWidget(splitter, 1)

        # ── Bottom Action Toolbar ────────────────────────────────────────────
        bar = QFrame(self)
        bar.setObjectName("glassCard")
        bar_lay = QHBoxLayout(bar)
        bar_lay.setContentsMargins(14, 9, 14, 9)
        bar_lay.setSpacing(8)

        self._btn_search = QPushButton("▶  Search Areas", bar)
        self._btn_search.setProperty("variant", "primary")
        self._btn_search.setCursor(Qt.PointingHandCursor)
        self._btn_search.clicked.connect(self._start_search)

        self._btn_stop = QPushButton("■  Stop", bar)
        self._btn_stop.setProperty("variant", "danger")
        self._btn_stop.setDisabled(True)
        self._btn_stop.clicked.connect(self._stop_all)

        self._btn_resume = QPushButton("▶  Resume Lookups", bar)
        self._btn_resume.setProperty("variant", "success")
        self._btn_resume.setDisabled(True)
        self._btn_resume.clicked.connect(self._start_enrichment)

        self._eta_badge = EtaBadge(bar)
        bar_lay.addWidget(self._btn_search)
        bar_lay.addWidget(self._btn_stop)
        bar_lay.addWidget(self._btn_resume)
        bar_lay.addWidget(self._eta_badge)
        bar_lay.addStretch(1)

        self._btn_tracer = QPushButton("📥  Send to Tracer", bar)
        self._btn_tracer.setDisabled(True)
        self._btn_tracer.clicked.connect(self._emit_send_to_tracer)

        self._btn_excel = QPushButton("📊  Excel", bar)
        self._btn_excel.setDisabled(True)
        self._btn_excel.clicked.connect(self._export_excel)

        self._btn_kml = QPushButton("🗺️  KML", bar)
        self._btn_kml.setDisabled(True)
        self._btn_kml.clicked.connect(self._export_kml)

        self._btn_geojson = QPushButton("🌐  GeoJSON", bar)
        self._btn_geojson.setDisabled(True)
        self._btn_geojson.clicked.connect(self._export_geojson)

        for b in (self._btn_tracer, self._btn_excel, self._btn_kml, self._btn_geojson):
            b.setCursor(Qt.PointingHandCursor)
            bar_lay.addWidget(b)

        outer.addWidget(bar)

    # ── Form Helpers ─────────────────────────────────────────────────────────
    def _current_mode(self) -> str:
        for name, rb in self._mode_buttons.items():
            if rb.isChecked():
                return name
        return "City"

    def _current_source(self) -> str:
        for key, rb in self._source_radios.items():
            if rb.isChecked():
                return key
        return "hybrid"

    def _on_mode_changed(self) -> None:
        mode = self._current_mode()
        self._state_row.setVisible(mode in ("City", "District"))
        self._loc_extra.setVisible(mode == "Locality")
        placeholders = {
            "City": "e.g. Delhi, Mumbai, Bengaluru",
            "District": "e.g. South Delhi, Agra",
            "State": "e.g. Delhi, Maharashtra, Rajasthan",
            "Locality": "e.g. Dwarka, Connaught Place",
            "Pincode": "e.g. 110001, 400001",
        }
        self._loc_input.setPlaceholderText(placeholders.get(mode, ""))

    def _apply_preset(self, loc: str, stype: str, sc: str) -> None:
        rb = self._mode_buttons.get(stype)
        if rb:
            rb.setChecked(True)
        self._loc_input.setText(loc)
        if stype == "Locality":
            self._loc_state_input.setText(sc)
        else:
            self._state_input.setText(sc)

    def _on_max_toggled(self, checked: bool) -> None:
        self._limit_input.setDisabled(checked)

    def _set_limit(self, val: int | str) -> None:
        if val == "max":
            self._max_cb.setChecked(True)
        else:
            self._max_cb.setChecked(False)
            self._limit_input.setText(str(val))

    def _select_full_city(self) -> None:
        self._type_dropdown.select_all()
        self._set_limit("max")

    # ── Filtering & Table Helpers ────────────────────────────────────────────
    def _on_filter_text_changed(self, text: str) -> None:
        self._proxy.set_search_query(text)
        self._update_shown_count()

    def _on_status_filter(self, mode: str) -> None:
        self._proxy.set_status_filter(mode)
        self._update_shown_count()

    def _update_shown_count(self) -> None:
        self._shown_lbl.setText(f"{self._proxy.rowCount()} of {self._model.rowCount()} shown")

    def _update_kpis(self) -> None:
        from utils.area_enrichment import pending_count

        rows = self._results
        found = sum(1 for r in rows if r.get("polygon_status") == "FOUND")
        retry = sum(1 for r in rows if r.get("polygon_status") == "NEEDS_RETRY")
        none_c = sum(1 for r in rows if r.get("polygon_status") == "NOT_FOUND")
        pending = pending_count(rows, self._pin_cb.isChecked()) if rows else 0

        self._kpi_total.set_value(len(rows))
        self._kpi_found.set_value(found)
        self._kpi_retry.set_value(retry)
        self._kpi_none.set_value(none_c)
        self._kpi_pending.set_value(pending)
        self._update_shown_count()

    def _selected_rows(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        sm = self._table.selectionModel()
        if not sm:
            return out
        for proxy_idx in sm.selectedRows():
            src_idx = self._proxy.mapToSource(proxy_idx)
            rec = self._model.get_row(src_idx.row())
            if rec:
                out.append(rec)
        return out

    def _copy_selected_rows(self) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        lines = []
        for r in rows:
            lines.append(
                "\t".join(
                    str(r.get(k) or "") if k != "display_name" else str(r.get("display_name") or r.get("name") or "")
                    for k, _l, _w in COLUMNS
                )
            )
        QGuiApplication.clipboard().setText("\n".join(lines))
        show_toast(self.window(), f"Copied {len(rows)} row(s) to clipboard", "info")

    def _open_context_menu(self, pos) -> None:
        rows = self._selected_rows()
        if not rows:
            return
        menu = QMenu(self)
        first = rows[0]
        maps_url = first.get("google_maps_url") or first.get("maps_url") or ""
        if not maps_url and first.get("latitude") and first.get("longitude"):
            maps_url = f"https://www.google.com/maps/search/?api=1&query={first['latitude']},{first['longitude']}"

        act_open = menu.addAction("🌐  Open in Google Maps")
        act_open.setEnabled(bool(maps_url))
        act_copy = menu.addAction(f"📋  Copy Selected ({len(rows)} row(s))")
        act_coords = menu.addAction("📍  Copy Coordinates")
        menu.addSeparator()
        act_tracer = menu.addAction(f"📥  Send {len(rows)} Row(s) to Boundary Tracer")

        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == act_open and maps_url:
            webbrowser.open(maps_url)
        elif chosen == act_copy:
            self._copy_selected_rows()
        elif chosen == act_coords:
            coords = "\n".join(f"{r.get('latitude', '')},{r.get('longitude', '')}" for r in rows)
            QGuiApplication.clipboard().setText(coords)
            show_toast(self.window(), f"Copied coordinates for {len(rows)} row(s)", "info")
        elif chosen == act_tracer:
            self.send_to_tracer.emit(rows)

    def _set_exports_enabled(self, enabled: bool) -> None:
        for b in (self._btn_tracer, self._btn_excel, self._btn_kml, self._btn_geojson):
            b.setEnabled(enabled)

    # ── Search & Background Enrichment ───────────────────────────────────────
    def _build_full_location(self) -> tuple[str, str, str]:
        mode = self._current_mode()
        raw = self._loc_input.text().strip()
        if mode == "Locality":
            sc = self._loc_state_input.text().strip().upper()
            dist = self._loc_district_input.text().strip()
            parts = [p for p in (raw, dist, sc if len(sc) == 2 else "") if p]
            return ", ".join(parts), sc, mode
        if mode == "State":
            full = raw if "state" in raw.lower() else f"{raw} State"
            return full, "", mode
        sc = self._state_input.text().strip().upper()
        if mode == "Pincode":
            return raw, sc, mode
        full = f"{raw}, {sc}" if sc and len(sc) == 2 else raw
        return full, sc, mode

    def _start_search(self) -> None:
        raw = self._loc_input.text().strip()
        if not raw:
            QMessageBox.warning(self, "Location Required", "Please enter a location name to search.")
            return
        selected_types = self._type_dropdown.get_selected()
        if not selected_types:
            QMessageBox.warning(self, "Area Type Required", "Please select at least one area category.")
            return

        if self._max_cb.isChecked():
            limit = None
        else:
            try:
                parsed = int(self._limit_input.text().strip())
                limit = parsed if parsed > 0 else None
            except ValueError:
                QMessageBox.warning(self, "Invalid Limit", "Enter a valid number or enable Fetch Maximum.")
                return

        full_loc, state_code, loc_type = self._build_full_location()
        self._cancel_enrichment()
        self._results = []
        self._model.set_rows([])
        self._update_kpis()
        self._set_exports_enabled(False)
        self._btn_resume.setDisabled(True)
        self._btn_search.setDisabled(True)
        self._btn_stop.setDisabled(False)
        self._last_city = full_loc
        self._search_running = True

        self._progress.setRange(0, 0)
        self._progress.show()
        self._log_drawer.append_log(f"Starting search in {full_loc} ({len(selected_types)} categories)...", "info")
        self._eta_badge.start(0, "Searching")
        self.status_changed.emit(f"Searching areas in {full_loc}...")
        self.busy_changed.emit(True, f"Searching {raw}...")

        self._search_thread = QThread(self)
        self._search_worker = AreaSearchWorker(
            city=full_loc,
            area_types=selected_types,
            limit=limit,
            source=self._current_source(),
            headless=self._headless_cb.isChecked(),
            state_code=state_code,
            strict_boundary=self._strict_cb.isChecked(),
            location_type=loc_type,
            include_pin_lookups=self._pin_cb.isChecked(),
            resume=not self._fresh_cb.isChecked(),
            always_supplement_gmaps=self._hybrid_gmaps_cb.isChecked(),
            district_sweep=self._district_sweep_cb.isChecked(),
        )
        self._search_worker.moveToThread(self._search_thread)
        self._search_thread.started.connect(self._search_worker.run)
        self._search_worker.log_message.connect(self._log_drawer.append_log)
        self._search_worker.results_ready.connect(self._on_results_ready)
        self._search_worker.error.connect(self._on_search_error)
        self._search_worker.finished.connect(self._on_search_finished)
        self._search_worker.finished.connect(self._search_thread.quit)
        self._search_thread.start()

    def _on_results_ready(self, results: list[dict[str, Any]], city: str, _types: list[str]) -> None:
        self._results = list(results or [])
        self._model.set_rows(self._results)
        self._update_kpis()
        self._set_exports_enabled(bool(self._results))
        if self._results:
            show_toast(self.window(), f"Found {len(self._results)} areas in {city}", "success")
        else:
            show_toast(self.window(), f"No areas found for {city}", "warning")

    def _on_search_error(self, msg: str) -> None:
        self._log_drawer.append_log(f"Search error: {msg}", "error")
        self._log_drawer.set_expanded(True)
        show_toast(self.window(), f"Search error: {msg}", "error")

    def _on_search_finished(self, stopped: bool, count: int) -> None:
        self._search_running = False
        self._progress.setRange(0, 100)
        self._progress.hide()
        self._btn_search.setDisabled(False)
        self._btn_stop.setDisabled(True)
        self.busy_changed.emit(False, "")

        if not count:
            msg = "Search stopped — no areas collected" if stopped else "No areas found"
            self.status_changed.emit(msg)
            self._eta_badge.finish("Stopped" if stopped else "Done")
        elif stopped:
            self.status_changed.emit(f"Search stopped — showing {count} areas")
            self._eta_badge.finish("Stopped")
            self._refresh_resume_btn()
        else:
            self.status_changed.emit(f"Loaded {count} areas in {self._last_city}")
            self._eta_badge.finish(f"{count} areas")
            self._start_enrichment()

    def _stop_all(self) -> None:
        if self._search_running and self._search_worker:
            self._search_worker.stop()
            self._log_drawer.append_log("Stopping search after current step...", "warn")
        if self._enrich_bridge and self._enrich_bridge.is_alive:
            self._enrich_bridge.stop()
            self._log_drawer.append_log("Stopping background lookups...", "warn")
        self._btn_stop.setDisabled(True)

    def _cancel_enrichment(self) -> None:
        self._enrich_gen += 1
        if self._enrich_bridge and self._enrich_bridge.is_alive:
            self._enrich_bridge.stop()
        self._enrich_bridge = None

    def _refresh_resume_btn(self) -> None:
        from utils.area_enrichment import pending_count

        busy = self._enrich_bridge is not None and self._enrich_bridge.is_alive
        n = 0 if (busy or self._search_running) else pending_count(self._results, self._pin_cb.isChecked())
        self._btn_resume.setEnabled(n > 0)
        self._btn_resume.setText(f"▶  Resume Lookups ({n})" if n else "▶  Resume Lookups")

    def _start_enrichment(self) -> None:
        from utils.area_enrichment import pending_count

        if self._search_running or not self._results:
            return
        if self._enrich_bridge and self._enrich_bridge.is_alive:
            return
        include_pin = self._pin_cb.isChecked()
        if not pending_count(self._results, include_pin):
            self._refresh_resume_btn()
            return

        self._enrich_gen += 1
        gen = self._enrich_gen
        bridge = EnrichmentBridge(self._results, include_pin=include_pin)
        self._enrich_bridge = bridge

        bridge.updates_ready.connect(lambda u, g=gen: self._on_enrich_updates(g, u))
        bridge.progress.connect(lambda d, t, g=gen: self._on_enrich_progress(g, d, t))
        bridge.done.connect(lambda s, g=gen: self._on_enrich_done(g, s))

        self._btn_resume.setDisabled(True)
        self._btn_stop.setDisabled(False)
        self._progress.setRange(0, max(1, bridge.total_rows))
        self._progress.setValue(0)
        self._progress.show()
        self._eta_badge.start(bridge.total_rows, "Lookups")
        self.busy_changed.emit(True, f"Enriching 0/{bridge.total_rows}...")
        self._log_drawer.append_log(f"Started background lookups for {bridge.total_rows} row(s).", "info")
        bridge.start()

    def _on_enrich_updates(self, gen: int, updates: dict[str, Any]) -> None:
        if gen != self._enrich_gen:
            return
        from utils.area_enrichment import apply_updates
        from utils.area_identity import assign_display_names

        changed = set(apply_updates(self._results, updates))
        if not changed:
            return
        try:
            from utils.pin_validation import validate_changed

            validate_changed(self._results, changed)
        except Exception:
            pass
        try:
            assign_display_names(self._results, self._last_city)
        except Exception:
            pass
        self._model.notify_rows_changed(changed)
        self._update_kpis()

    def _on_enrich_progress(self, gen: int, done: int, total: int) -> None:
        if gen != self._enrich_gen:
            return
        self._progress.setValue(done)
        self._eta_badge.update_progress(done, total, "Lookups")
        self.busy_changed.emit(True, f"Enriching {done}/{total}...")
        self.status_changed.emit(f"Background lookups: {done}/{total} rows")

    def _on_enrich_done(self, gen: int, summary: dict[str, Any]) -> None:
        if gen != self._enrich_gen:
            return
        from utils.area_identity import assign_display_names

        self._enrich_bridge = None
        assign_display_names(self._results, self._last_city)
        self._model.notify_rows_changed()
        self._update_kpis()
        self._progress.hide()
        self._btn_stop.setDisabled(True)
        self.busy_changed.emit(False, "")
        self._eta_badge.finish("Stopped" if summary.get("stopped") else "Lookups done")
        self._refresh_resume_btn()

        msg = (
            f"Lookups {'stopped' if summary.get('stopped') else 'finished'}: "
            f"{summary.get('COMPLETE', 0)} completed, {summary.get('cache_hits', 0)} cached, "
            f"{summary.get('network_calls', 0)} online"
        )
        self._log_drawer.append_log(msg, "warn" if summary.get("stopped") else "success")
        self.status_changed.emit(msg)
        show_toast(self.window(), msg, "warning" if summary.get("stopped") else "success")

    # ── Exports & Cross-Tab Actions ──────────────────────────────────────────
    def _emit_send_to_tracer(self) -> None:
        rows = self._selected_rows() or self._results
        if rows:
            self.send_to_tracer.emit(rows)

    def _export_excel(self) -> None:
        if not self._results:
            return
        from utils.area_explorer import save_area_to_excel
        from utils.area_identity import assign_display_names
        from utils.excel_handler import get_user_downloads_dir

        path, _ = QFileDialog.getSaveFileName(self, "Save Excel", get_user_downloads_dir(), "Excel Workbook (*.xlsx)")
        if not path:
            return
        try:
            assign_display_names(self._results, self._last_city)
            try:
                from utils.pin_validation import validate_records

                validate_records(self._results)
            except Exception:
                pass
            save_area_to_excel(list(self._results), path)
            show_toast(self.window(), "Excel exported successfully", "success")
            self._log_drawer.append_log(f"Exported Excel: {path}", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _export_kml(self) -> None:
        if not self._results:
            return
        from utils.area_explorer import save_area_to_kml
        from utils.excel_handler import get_user_downloads_dir

        path, _ = QFileDialog.getSaveFileName(self, "Save KML", get_user_downloads_dir(), "KML File (*.kml)")
        if not path:
            return
        try:
            save_area_to_kml(list(self._results), path)
            show_toast(self.window(), "KML exported successfully", "success")
            self._log_drawer.append_log(f"Exported KML: {path}", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _export_geojson(self) -> None:
        if not self._results:
            return
        from utils.area_explorer import save_area_to_geojson
        from utils.excel_handler import get_user_downloads_dir

        path, _ = QFileDialog.getSaveFileName(
            self, "Save GeoJSON", get_user_downloads_dir(), "GeoJSON File (*.geojson *.json)"
        )
        if not path:
            return
        try:
            save_area_to_geojson(list(self._results), path)
            show_toast(self.window(), "GeoJSON exported successfully", "success")
            self._log_drawer.append_log(f"Exported GeoJSON: {path}", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))
