"""PySide6 Boundary Validator tab reusing utils.area_boundary_validator."""

from __future__ import annotations

import os
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ui.map.map_widget import MapCanvasWidget
from ui.theme import DANGER, SUCCESS, WARNING
from ui.widgets.card import GlassCard, KpiPill
from ui.widgets.eta_badge import EtaBadge
from ui.widgets.log_drawer import LogDrawer
from ui.widgets.path_picker import PathDisplayEdit
from ui.widgets.toast import show_toast


_COLS: list[tuple[str, str, int]] = [
    ("name", "Area Name", 190),
    ("parent_area", "Parent Area", 145),
    ("type", "Type", 95),
    ("status", "Validation Status", 145),
    ("points", "Points", 70),
    ("query", "Search Query", 210),
]


class _ValSignals(QObject):
    progress = Signal(int, int, dict, dict)
    log_message = Signal(str, str)
    complete = Signal(dict)


class _ValidatorTableModel(QAbstractTableModel):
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
            if key == "points":
                info = row.get("boundary_info") or {}
                pts = info.get("polygon_points", 0)
                return str(len(pts) if isinstance(pts, (list, tuple)) else pts or 0)
            return str(row.get(key) or "")
        if role == Qt.ForegroundRole and key == "status":
            hb = row.get("has_boundary")
            if hb is True:
                return QColor(SUCCESS)
            if hb is False:
                return QColor(DANGER)
            return QColor(WARNING)
        if role == Qt.TextAlignmentRole and key in ("type", "status", "points"):
            return Qt.AlignCenter
        return None

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def update_row_by_index(self, idx_1based: int, item: dict[str, Any]) -> None:
        idx = idx_1based - 1
        if 0 <= idx < len(self._rows):
            self._rows[idx] = item
            self.dataChanged.emit(self.index(idx, 0), self.index(idx, len(_COLS) - 1))

    def rows(self) -> list[dict[str, Any]]:
        return self._rows


class BoundaryValidatorTab(QWidget):
    """Validates Google Maps red perimeter outlines for Area Explorer datasets."""

    status_changed = Signal(str)
    busy_changed = Signal(bool, str)
    send_to_tracer = Signal(list)

    def __init__(self, get_active_areas=None, parent=None):
        super().__init__(parent)
        self._get_active_areas = get_active_areas
        self._records: list[dict[str, Any]] = []
        self._validator = None
        self._signals = _ValSignals(self)
        self._signals.progress.connect(self._on_progress)
        self._signals.log_message.connect(self._log_message)
        self._signals.complete.connect(self._on_complete)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        left = QWidget(splitter)
        left.setMinimumWidth(270)
        left.setMaximumWidth(400)
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 8, 0)
        left_lay.setSpacing(10)

        c_src = GlassCard("🛡️  Area Source", "Import active Area Explorer results or upload a file", parent=left)
        btn_active = QPushButton("Use Active Area Explorer Results", c_src)
        btn_active.setProperty("variant", "chip")
        btn_active.clicked.connect(self._load_active_areas)
        btn_file = QPushButton("Upload File (.xlsx, .csv, .txt)", c_src)
        btn_file.setProperty("variant", "chip")
        btn_file.clicked.connect(self._load_file)
        c_src.body.addWidget(btn_active)
        c_src.body.addWidget(btn_file)
        left_lay.addWidget(c_src)

        c_cfg = GlassCard("⚙️  Validation Settings", parent=left)
        m_row = QHBoxLayout()
        lbl_m = QLabel("Mode:", c_cfg)
        lbl_m.setObjectName("mutedLabel")
        self._mode_combo = QComboBox(c_cfg)
        self._mode_combo.addItems(["fast", "deep"])
        m_row.addWidget(lbl_m)
        m_row.addWidget(self._mode_combo, 1)
        c_cfg.body.addLayout(m_row)

        w_row = QHBoxLayout()
        lbl_w = QLabel("Parallel Workers:", c_cfg)
        lbl_w.setObjectName("mutedLabel")
        self._workers_spin = QSpinBox(c_cfg)
        self._workers_spin.setRange(1, 8)
        self._workers_spin.setValue(3)
        w_row.addWidget(lbl_w)
        w_row.addStretch(1)
        w_row.addWidget(self._workers_spin)
        c_cfg.body.addLayout(w_row)

        self._out_input = PathDisplayEdit(
            os.path.abspath("boundaries/validated_areas"),
            mode="dir",
            dialog_title="Select Validation Output Folder",
            parent=c_cfg,
        )
        c_cfg.body.addWidget(self._out_input)

        self._headless_cb = QCheckBox("Headless Mode (silent background browsers)", c_cfg)
        self._headless_cb.setChecked(True)
        c_cfg.body.addWidget(self._headless_cb)
        left_lay.addWidget(c_cfg)
        left_lay.addStretch(1)

        right = QWidget(splitter)
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(10, 0, 0, 0)
        right_lay.setSpacing(10)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self._kpi_total = KpiPill("Loaded", "0", "#f8fafc", right)
        self._kpi_valid = KpiPill("Confirmed", "0", SUCCESS, right)
        self._kpi_none = KpiPill("No Boundary", "0", DANGER, right)
        for p in (self._kpi_total, self._kpi_valid, self._kpi_none):
            kpi_row.addWidget(p)
        kpi_row.addStretch(1)
        right_lay.addLayout(kpi_row)

        tbl_card = GlassCard(parent=right)
        tbl_card.body.setContentsMargins(14, 12, 14, 12)
        tbl_card.body.setSpacing(8)

        self._progress = QProgressBar(tbl_card)
        self._progress.setValue(0)
        self._progress.hide()
        tbl_card.body.addWidget(self._progress)

        self._model = _ValidatorTableModel(self)
        self._table = QTableView(tbl_card)
        self._table.setModel(self._model)
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.clicked.connect(self._preview_selected_row)
        for i, (_k, _l, w) in enumerate(_COLS):
            self._table.setColumnWidth(i, w)
        QShortcut(QKeySequence.Copy, self._table, self._copy_selected)
        tbl_card.body.addWidget(self._table, 1)
        right_lay.addWidget(tbl_card, 1)

        # Mini Leaflet polygon preview card
        self.preview_map = MapCanvasWidget(show_queue=False, show_results=False, parent=right)
        self.preview_map.setMinimumHeight(210)
        right_lay.addWidget(self.preview_map, 0)

        self._log_drawer = LogDrawer("Boundary Validator Log", right)
        self._log_drawer.hide()

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 38)
        splitter.setStretchFactor(1, 62)
        splitter.setSizes([410, 830])
        outer.addWidget(splitter, 1)

        bar = QFrame(self)
        bar.setObjectName("glassCard")
        b_lay = QHBoxLayout(bar)
        b_lay.setContentsMargins(14, 9, 14, 9)
        b_lay.setSpacing(8)

        self._btn_start = QPushButton("▶  Start Validation", bar)
        self._btn_start.setProperty("variant", "primary")
        self._btn_start.clicked.connect(self._start)

        self._btn_stop = QPushButton("■  Stop", bar)
        self._btn_stop.setProperty("variant", "danger")
        self._btn_stop.setDisabled(True)
        self._btn_stop.clicked.connect(self._stop)

        self._btn_tracer = QPushButton("📥  Send Confirmed to Tracer", bar)
        self._btn_tracer.setDisabled(True)
        self._btn_tracer.clicked.connect(self._send_confirmed)

        self._btn_excel = QPushButton("📊  Export Excel", bar)
        self._btn_excel.setDisabled(True)
        self._btn_excel.clicked.connect(self._export_excel)

        self._eta_badge = EtaBadge(bar)
        b_lay.addWidget(self._btn_start)
        b_lay.addWidget(self._btn_stop)
        b_lay.addWidget(self._eta_badge)
        b_lay.addStretch(1)
        b_lay.addWidget(self._btn_tracer)
        b_lay.addWidget(self._btn_excel)
        outer.addWidget(bar)

    def _load_active_areas(self) -> None:
        if not self._get_active_areas:
            return
        raw = self._get_active_areas() or []
        if not raw:
            show_toast(self.window(), "No active Area Explorer results yet", "warning")
            return
        from utils.area_boundary_validator import load_area_records

        self._records = load_area_records(raw)
        self._model.set_rows(self._records)
        self._kpi_total.set_value(len(self._records))
        self._kpi_valid.set_value(0)
        self._kpi_none.set_value(0)
        show_toast(self.window(), f"Loaded {len(self._records)} active area(s)", "success")

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Area Explorer Export", "", "Supported (*.xlsx *.xls *.csv *.txt)"
        )
        if not path:
            return
        try:
            from utils.area_boundary_validator import load_area_records

            self._records = load_area_records(path)
            self._model.set_rows(self._records)
            self._kpi_total.set_value(len(self._records))
            self._kpi_valid.set_value(0)
            self._kpi_none.set_value(0)
            show_toast(self.window(), f"Loaded {len(self._records)} area(s) from file", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Load Failed", str(exc))

    def _preview_selected_row(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        import json as _json

        row = self._model.rows()[index.row()]
        self.preview_map.clear_overlays()
        info = row.get("boundary_info") or {}
        gj_path = info.get("geojson_path")
        name = str(row.get("name") or row.get("query") or "Area")
        if gj_path and os.path.isfile(str(gj_path)):
            try:
                with open(gj_path, "r", encoding="utf-8") as f:
                    feat = _json.load(f)
                self.preview_map.add_boundary_geojson(feat, {"name": name})
                return
            except Exception:
                pass
        lat, lon = row.get("latitude"), row.get("longitude")
        if lat and lon:
            try:
                self.preview_map.add_marker(float(lat), float(lon), name, "#F59E0B")
                self.preview_map.fit_all()
            except Exception:
                pass

    def _pick_output(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Output Folder", self._out_input.text())
        if folder:
            self._out_input.setText(folder)

    def _start(self) -> None:
        if not self._records:
            QMessageBox.warning(self, "No Areas", "Load active Area Explorer results or upload a file first.")
            return
        from utils.area_boundary_validator import AreaBoundaryValidator

        self._btn_start.setDisabled(True)
        self._btn_stop.setDisabled(False)
        self._btn_excel.setDisabled(True)
        self._btn_tracer.setDisabled(True)
        self._progress.setRange(0, len(self._records))
        self._progress.setValue(0)
        self._progress.show()
        self._eta_badge.start(len(self._records), "Validating")
        self.busy_changed.emit(True, f"Validating 0/{len(self._records)}...")

        self._validator = AreaBoundaryValidator(
            records=self._records,
            output_dir=self._out_input.text().strip() or None,
            headless=self._headless_cb.isChecked(),
            workers=self._workers_spin.value(),
            mode=self._mode_combo.currentText(),
            on_progress=lambda i, t, item, st: self._signals.progress.emit(i, t, item, st),
            on_log=lambda m, tag="normal": self._signals.log_message.emit(str(m), str(tag)),
            on_complete=lambda s: self._signals.complete.emit(s),
        )
        self._validator.start()

    def _stop(self) -> None:
        if self._validator:
            self._validator.stop()
        self._btn_stop.setDisabled(True)

    def _on_progress(self, idx: int, total: int, item: dict[str, Any], stats: dict[str, Any]) -> None:
        self._model.update_row_by_index(idx, item)
        tested = stats.get("tested", idx)
        self._progress.setValue(tested)
        self._kpi_valid.set_value(stats.get("valid", 0))
        self._kpi_none.set_value(stats.get("no_boundary", 0))
        self._eta_badge.update_progress(tested, total, "Validating")
        self.busy_changed.emit(True, f"Validating {tested}/{total}...")

    def _log_message(self, msg: str, tag: str) -> None:
        self._log_drawer.append_log(msg, tag)

    def _on_complete(self, summary: dict[str, Any]) -> None:
        self._records = summary.get("records", self._records)
        self._progress.hide()
        self._btn_start.setDisabled(False)
        self._btn_stop.setDisabled(True)
        has_valid = summary.get("validated", 0) > 0
        self._btn_excel.setEnabled(bool(self._records))
        self._btn_tracer.setEnabled(has_valid)
        if self._records:
            try:
                from utils.db_handler import save_validated_boundaries

                saved = save_validated_boundaries(self._records)
                self._log_drawer.append_log(f"Saved {saved} validated boundary record(s) to History.", "success")
            except Exception as exc:
                self._log_drawer.append_log(f"Could not save validation results to History: {exc}", "warn")
        self.busy_changed.emit(False, "")
        self._eta_badge.finish("Done")
        msg = f"Validation complete: {summary.get('validated', 0)} confirmed, {summary.get('no_boundary', 0)} without boundary"
        self.status_changed.emit(msg)
        show_toast(self.window(), msg, "success")

    def _send_confirmed(self) -> None:
        valid = [r for r in self._model.rows() if r.get("has_boundary") is True]
        if valid:
            self.send_to_tracer.emit(valid)

    def _export_excel(self) -> None:
        from utils.area_boundary_validator import export_validated_to_excel
        from utils.excel_handler import get_user_downloads_dir

        path, _ = QFileDialog.getSaveFileName(self, "Save Validated Excel", get_user_downloads_dir(), "Excel Workbook (*.xlsx)")
        if not path:
            return
        try:
            export_validated_to_excel(self._model.rows(), path, only_validated=False)
            show_toast(self.window(), "Validation report exported", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _copy_selected(self) -> None:
        sm = self._table.selectionModel()
        if not sm:
            return
        lines = []
        for idx in sm.selectedRows():
            r = self._model.rows()[idx.row()]
            lines.append("\t".join(str(r.get(k) or "") for k, _l, _w in _COLS))
        if lines:
            QGuiApplication.clipboard().setText("\n".join(lines))
            show_toast(self.window(), f"Copied {len(lines)} row(s)", "info")
