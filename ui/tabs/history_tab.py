"""Paginated SQLite History tab reusing utils.db_handler."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ui.widgets.card import GlassCard
from ui.widgets.toast import show_toast


class _HistoryTableModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._columns: tuple[str, ...] = ()
        self._rows: list[tuple[Any, ...]] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._columns)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self._columns[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        if role == Qt.DisplayRole:
            val = self._rows[index.row()][index.column()]
            return "" if val is None else str(val)
        return None

    def set_data(self, columns: tuple[str, ...], rows: list[tuple[Any, ...]]) -> None:
        self.beginResetModel()
        self._columns = columns
        self._rows = rows
        self.endResetModel()


class HistoryTab(QWidget):
    """Read-only paginated history browser over jarvis_maps.db tables."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._page = 1
        self._page_size = 50
        self._total = 0
        self._registry: dict[str, dict[str, Any]] = {}

        self._build_ui()
        self._load_registry()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        card = GlassCard(parent=self)
        card.body.setContentsMargins(14, 12, 14, 12)
        card.body.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)

        lbl_tbl = QLabel("Table:", card)
        lbl_tbl.setObjectName("mutedLabel")
        self._table_combo = QComboBox(card)
        self._table_combo.setMinimumWidth(190)
        self._table_combo.currentTextChanged.connect(self._on_table_changed)

        self._search = QLineEdit(card)
        self._search.setPlaceholderText("Search records in selected table...")
        self._search.returnPressed.connect(self._reset_and_load)

        btn_search = QPushButton("Search", card)
        btn_search.setProperty("variant", "primary")
        btn_search.clicked.connect(self._reset_and_load)

        btn_refresh = QPushButton("↻  Refresh", card)
        btn_refresh.clicked.connect(self._load_page)

        top.addWidget(lbl_tbl)
        top.addWidget(self._table_combo)
        top.addWidget(self._search, 1)
        top.addWidget(btn_search)
        top.addWidget(btn_refresh)
        card.body.addLayout(top)

        self._model = _HistoryTableModel(self)
        self._view = QTableView(card)
        self._view.setModel(self._model)
        self._view.setAlternatingRowColors(True)
        self._view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self._view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._view.verticalHeader().setVisible(False)
        self._view.verticalHeader().setDefaultSectionSize(28)
        self._view.horizontalHeader().setStretchLastSection(True)
        self._view.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        QShortcut(QKeySequence.Copy, self._view, self._copy_selected)
        card.body.addWidget(self._view, 1)

        pager = QHBoxLayout()
        pager.setSpacing(8)
        self._info_lbl = QLabel("0 records", card)
        self._info_lbl.setObjectName("mutedLabel")
        self._btn_prev = QPushButton("←  Prev", card)
        self._btn_prev.clicked.connect(self._prev_page)
        self._page_lbl = QLabel("Page 1 / 1", card)
        self._page_lbl.setObjectName("hintLabel")
        self._btn_next = QPushButton("Next  →", card)
        self._btn_next.clicked.connect(self._next_page)

        pager.addWidget(self._info_lbl)
        pager.addStretch(1)
        pager.addWidget(self._btn_prev)
        pager.addWidget(self._page_lbl)
        pager.addWidget(self._btn_next)
        card.body.addLayout(pager)

        root.addWidget(card, 1)

    def refresh(self) -> None:
        """Reload the currently selected table from jarvis_maps.db."""
        if not self._registry:
            self._load_registry()
        else:
            self._load_page()

    @staticmethod
    def _build_table_registry(db_handler) -> dict[str, dict[str, Any]]:
        return {
            "Area Explorer": {
                "count_fn": db_handler.count_area_explorer,
                "query_fn": db_handler.query_area_explorer,
                "columns": ("#", "Name", "Type", "Parent Area", "District", "State", "PIN", "Polygon", "Source", "Created"),
                "widths": {"#": 52, "Name": 190, "Type": 110, "Parent Area": 140, "District": 125, "State": 100, "PIN": 76, "Polygon": 88, "Source": 110, "Created": 145},
                "row_builder": lambda i, r: (
                    i, r.get("name", ""), r.get("display_type") or r.get("settlement_type", ""),
                    r.get("parent_area", ""), r.get("district", ""), r.get("state", ""),
                    r.get("postal_code", ""), r.get("polygon_status", ""), r.get("source", ""),
                    r.get("created_at", ""),
                ),
            },
            "Amenity Finder": {
                "count_fn": db_handler.count_amenities,
                "query_fn": db_handler.query_amenities,
                "columns": ("#", "Name", "Amenity", "Area", "Rating", "Phone", "Address", "Hours", "Timestamp"),
                "widths": {"#": 58, "Name": 200, "Amenity": 110, "Area": 135, "Rating": 68, "Phone": 120, "Address": 220, "Hours": 140, "Timestamp": 145},
                "row_builder": lambda i, r: (
                    i, r.get("name", ""), r.get("amenity", ""), r.get("area", ""),
                    r.get("rating", ""), r.get("phone", ""), r.get("address", ""),
                    r.get("opening_hours", ""), r.get("timestamp", ""),
                ),
            },
            "Coordinates Extractor": {
                "count_fn": db_handler.count_coordinates,
                "query_fn": db_handler.query_coordinates,
                "columns": ("#", "Place", "Latitude", "Longitude", "Status", "Address", "Timestamp"),
                "widths": {"#": 52, "Place": 190, "Latitude": 105, "Longitude": 105, "Status": 88, "Address": 260, "Timestamp": 145},
                "row_builder": lambda i, r: (
                    i, r.get("place", ""), r.get("latitude", ""), r.get("longitude", ""),
                    r.get("status", ""), r.get("address", ""), r.get("timestamp", ""),
                ),
            },
            "Boundary Tracer": {
                "count_fn": db_handler.count_boundaries,
                "query_fn": db_handler.query_boundaries,
                "columns": ("#", "Query", "Display Name", "Status", "Points", "Source", "GeoJSON", "KML", "Timestamp"),
                "widths": {"#": 52, "Query": 165, "Display Name": 195, "Status": 85, "Points": 70, "Source": 105, "GeoJSON": 160, "KML": 160, "Timestamp": 145},
                "row_builder": lambda i, r: (
                    i, r.get("query", ""), r.get("display_name", ""), r.get("status", ""),
                    r.get("polygon_points", ""), r.get("source", ""), r.get("geojson_path", ""),
                    r.get("kml_path", ""), r.get("timestamp", ""),
                ),
            },
            "Boundary Validator": {
                "count_fn": db_handler.count_validated_boundaries,
                "query_fn": db_handler.query_validated_boundaries,
                "columns": ("#", "Name", "Parent Area", "District", "Type", "Has Boundary", "Points", "Method", "Timestamp"),
                "widths": {"#": 52, "Name": 180, "Parent Area": 140, "District": 125, "Type": 105, "Has Boundary": 98, "Points": 70, "Method": 105, "Timestamp": 145},
                "row_builder": lambda i, r: (
                    i, r.get("name") or r.get("area_name", ""), r.get("parent_area", ""),
                    r.get("district", ""), r.get("type") or r.get("display_type", ""),
                    "Yes" if r.get("has_boundary") else "No", r.get("polygon_points", ""),
                    r.get("method") or r.get("validation_method", ""), r.get("timestamp", ""),
                ),
            },
            "Bulk Runner": {
                "count_fn": db_handler.count_bulk_jobs,
                "query_fn": db_handler.query_bulk_jobs,
                "columns": ("#", "Job ID", "Amenity", "Area", "District", "Level", "Limit", "Status", "Found", "Timestamp"),
                "widths": {"#": 52, "Job ID": 85, "Amenity": 115, "Area": 135, "District": 120, "Level": 80, "Limit": 65, "Status": 95, "Found": 70, "Timestamp": 145},
                "row_builder": lambda i, r: (
                    i, r.get("job_id", ""), r.get("amenity", ""), r.get("area", ""),
                    r.get("district", ""), r.get("level", ""), r.get("job_limit", ""),
                    r.get("status", ""), r.get("total_found", ""), r.get("timestamp", ""),
                ),
            },
            "Route Distance": {
                "count_fn": db_handler.count_route_distances,
                "query_fn": db_handler.query_route_distances,
                "columns": ("#", "Label", "Origin", "Destination", "Distance (km)", "Duration", "Mode", "Engine", "Status", "Timestamp"),
                "widths": {"#": 52, "Label": 145, "Origin": 140, "Destination": 140, "Distance (km)": 98, "Duration": 95, "Mode": 80, "Engine": 115, "Status": 85, "Timestamp": 145},
                "row_builder": lambda i, r: (
                    i, r.get("pair_label", ""),
                    f"{r.get('origin_lat', '')},{r.get('origin_lng', '')}",
                    f"{r.get('dest_lat', '')},{r.get('dest_lng', '')}",
                    r.get("distance_km", ""), r.get("duration_text", ""),
                    r.get("travel_mode", ""), r.get("engine", ""), r.get("status", ""),
                    r.get("timestamp", ""),
                ),
            },
            "Harvest Checkpoints": {
                "count_fn": db_handler.count_checkpoints,
                "query_fn": db_handler.query_checkpoints,
                "columns": ("#", "Tile ID", "Region", "Status", "Items", "Depth", "Updated"),
                "widths": {"#": 52, "Tile ID": 150, "Region": 220, "Status": 110, "Items": 75, "Depth": 65, "Updated": 155},
                "row_builder": lambda i, r: (
                    i, r.get("tile_id", ""), r.get("region_name", ""), r.get("status", ""),
                    r.get("items_count", ""), r.get("depth", ""), r.get("updated_at_str", ""),
                ),
            },
        }

    def _load_registry(self) -> None:
        try:
            from utils import db_handler

            self._registry = self._build_table_registry(db_handler)
        except Exception as exc:
            self._registry = {}
            self._info_lbl.setText(f"Failed to load database tables: {exc}")

        names = list(self._registry.keys())
        self._table_combo.blockSignals(True)
        self._table_combo.clear()
        self._table_combo.addItems(names)
        if "Area Explorer" in names:
            self._table_combo.setCurrentText("Area Explorer")
        self._table_combo.blockSignals(False)
        if names:
            self._load_page()

    def _on_table_changed(self, _name: str) -> None:
        self._reset_and_load()

    def _reset_and_load(self) -> None:
        self._page = 1
        self._load_page()

    def _prev_page(self) -> None:
        if self._page > 1:
            self._page -= 1
            self._load_page()

    def _next_page(self) -> None:
        max_page = max(1, (self._total + self._page_size - 1) // self._page_size)
        if self._page < max_page:
            self._page += 1
            self._load_page()

    def _load_page(self) -> None:
        name = self._table_combo.currentText()
        spec = self._registry.get(name)
        if not spec:
            return
        term = self._search.text().strip() or None
        try:
            self._total = int(spec["count_fn"](search_term=term))
            raw_rows = spec["query_fn"](search_term=term, page=self._page, page_size=self._page_size) or []
            cols = tuple(spec["columns"])
            builder = spec["row_builder"]
            start = (self._page - 1) * self._page_size
            rows = [tuple(builder(start + i + 1, r)) for i, r in enumerate(raw_rows)]
            self._model.set_data(cols, rows)

            widths = spec.get("widths") or {}
            for idx, col in enumerate(cols):
                self._view.setColumnWidth(idx, int(widths.get(col, 120)))

            max_page = max(1, (self._total + self._page_size - 1) // self._page_size)
            self._info_lbl.setText(f"{self._total} record(s) in {name}")
            self._page_lbl.setText(f"Page {self._page} / {max_page}")
            self._btn_prev.setEnabled(self._page > 1)
            self._btn_next.setEnabled(self._page < max_page)
        except Exception as exc:
            self._info_lbl.setText(f"Failed to load history: {exc}")

    def _copy_selected(self) -> None:
        sm = self._view.selectionModel()
        if not sm:
            return
        lines = []
        for idx in sm.selectedRows():
            r = idx.row()
            vals = [self._model.data(self._model.index(r, c), Qt.DisplayRole) or "" for c in range(self._model.columnCount())]
            lines.append("\t".join(vals))
        if lines:
            QGuiApplication.clipboard().setText("\n".join(lines))
            show_toast(self.window(), f"Copied {len(lines)} history row(s)", "info")
