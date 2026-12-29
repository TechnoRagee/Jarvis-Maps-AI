"""PySide6 Route Distance tab reusing utils.route_distance."""

from __future__ import annotations

import threading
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
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ui.map.map_widget import MapCanvasWidget
from ui.theme import ACCENT_CYAN_LIGHT, DANGER, SUCCESS, WARNING
from ui.widgets.card import GlassCard, KpiPill
from ui.widgets.eta_badge import EtaBadge
from ui.widgets.log_drawer import LogDrawer
from ui.widgets.toast import show_toast


_COLS: list[tuple[str, str, int]] = [
    ("pair_label", "Label", 140),
    ("origin", "Origin", 150),
    ("destination", "Destination", 150),
    ("distance_km", "Distance (km)", 95),
    ("duration_text", "Duration", 100),
    ("engine", "Engine", 100),
    ("status", "Status", 95),
]


class _RouteSignals(QObject):
    row_done = Signal(int, dict)
    log_message = Signal(str, str)
    complete = Signal(list)


class _RouteTableModel(QAbstractTableModel):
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
            if key == "origin":
                return f"{row.get('origin_lat', '')}, {row.get('origin_lng', '')}"
            if key == "destination":
                return f"{row.get('dest_lat', '')}, {row.get('dest_lng', '')}"
            val = row.get(key)
            return "" if val is None else str(val)
        if role == Qt.ForegroundRole and key == "status":
            st = str(row.get("status") or "")
            if st == "Success":
                return QColor(SUCCESS)
            if st == "Pending":
                return QColor(WARNING)
            return QColor(DANGER)
        if role == Qt.TextAlignmentRole and key in ("distance_km", "duration_text", "engine", "status"):
            return Qt.AlignCenter
        return None

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def update_row(self, idx: int, row: dict[str, Any]) -> None:
        if 0 <= idx < len(self._rows):
            self._rows[idx] = row
            self.dataChanged.emit(self.index(idx, 0), self.index(idx, len(_COLS) - 1))

    def rows(self) -> list[dict[str, Any]]:
        return self._rows


class RouteDistanceTab(QWidget):
    """Computes road distance and travel duration via hybrid OSRM + Google Maps."""

    status_changed = Signal(str)
    busy_changed = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []
        self._runner = None
        self._signals = _RouteSignals(self)
        self._signals.row_done.connect(self._on_row_done)
        self._signals.log_message.connect(self._on_log)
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
        left.setMaximumWidth(420)
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 8, 0)
        left_lay.setSpacing(10)

        c_in = GlassCard(
            "🛣️  Coordinate Pairs",
            "Paste pairs (lat1,lng1 -> lat2,lng2) or load a CSV/Excel file",
            parent=left,
        )
        self._paste_edit = QPlainTextEdit(c_in)
        self._paste_edit.setPlaceholderText("28.6139,77.2090 -> 28.5355,77.3910\n28.7041,77.1025 -> 28.4595,77.0266")
        self._paste_edit.setStyleSheet(
            "QPlainTextEdit { background:#131827; border:1px solid rgba(148,163,184,0.18); "
            "border-radius:9px; color:#f8fafc; font-family:'Consolas'; font-size:11px; padding:8px; }"
        )
        c_in.body.addWidget(self._paste_edit, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        btn_parse = QPushButton("Parse Pairs", c_in)
        btn_parse.setProperty("variant", "chip")
        btn_parse.clicked.connect(self._parse_pasted)
        btn_load = QPushButton("Load File", c_in)
        btn_load.setProperty("variant", "chip")
        btn_load.clicked.connect(self._load_file)
        btn_sample = QPushButton("Sample CSV", c_in)
        btn_sample.setProperty("variant", "chip")
        btn_sample.clicked.connect(self._save_sample)
        btn_row.addWidget(btn_parse)
        btn_row.addWidget(btn_load)
        btn_row.addWidget(btn_sample)
        btn_row.addStretch(1)
        c_in.body.addLayout(btn_row)
        left_lay.addWidget(c_in, 1)

        c_cfg = GlassCard("⚙️  Routing Engine", parent=left)
        eng_row = QHBoxLayout()
        lbl_e = QLabel("Engine:", c_cfg)
        lbl_e.setObjectName("mutedLabel")
        self._engine_combo = QComboBox(c_cfg)
        self._engine_combo.addItems(["OSRM (Fast API)", "Google Maps (Browser)"])
        eng_row.addWidget(lbl_e)
        eng_row.addWidget(self._engine_combo, 1)
        c_cfg.body.addLayout(eng_row)

        mode_row = QHBoxLayout()
        lbl_m = QLabel("Mode:", c_cfg)
        lbl_m.setObjectName("mutedLabel")
        self._mode_combo = QComboBox(c_cfg)
        self._mode_combo.addItems(["Driving", "Walking", "Cycling"])
        mode_row.addWidget(lbl_m)
        mode_row.addWidget(self._mode_combo, 1)
        c_cfg.body.addLayout(mode_row)

        w_row = QHBoxLayout()
        lbl_w = QLabel("Workers:", c_cfg)
        lbl_w.setObjectName("mutedLabel")
        self._workers_spin = QSpinBox(c_cfg)
        self._workers_spin.setRange(1, 8)
        self._workers_spin.setValue(4)
        w_row.addWidget(lbl_w)
        w_row.addStretch(1)
        w_row.addWidget(self._workers_spin)
        c_cfg.body.addLayout(w_row)

        self._fallback_cb = QCheckBox("Fallback to Google Maps if OSRM fails", c_cfg)
        self._fallback_cb.setChecked(True)
        c_cfg.body.addWidget(self._fallback_cb)

        self._headless_cb = QCheckBox("Headless Mode (for Google Maps)", c_cfg)
        self._headless_cb.setChecked(True)
        c_cfg.body.addWidget(self._headless_cb)
        left_lay.addWidget(c_cfg)

        right = QWidget(splitter)
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(10, 0, 0, 0)
        right_lay.setSpacing(10)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self._kpi_total = KpiPill("Pairs", "0", "#f8fafc", right)
        self._kpi_ok = KpiPill("Resolved", "0", SUCCESS, right)
        self._kpi_fail = KpiPill("Failed", "0", DANGER, right)
        self._kpi_km = KpiPill("Total km", "0.0", ACCENT_CYAN_LIGHT, right)
        for p in (self._kpi_total, self._kpi_ok, self._kpi_fail, self._kpi_km):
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

        self._model = _RouteTableModel(self)
        self._table = QTableView(tbl_card)
        self._table.setModel(self._model)
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.clicked.connect(self._focus_selected_route)
        for i, (_k, _l, w) in enumerate(_COLS):
            self._table.setColumnWidth(i, w)
        QShortcut(QKeySequence.Copy, self._table, self._copy_selected)
        tbl_card.body.addWidget(self._table, 1)
        left_lay.addWidget(tbl_card, 1)

        # Right 65%: Embedded Leaflet route map
        self.map = MapCanvasWidget(show_queue=False, show_results=False, parent=splitter)
        right_lay.addWidget(self.map, 1)

        self._log_drawer = LogDrawer("Route Distance Log", right)
        self._log_drawer.hide()

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 35)
        splitter.setStretchFactor(1, 65)
        splitter.setSizes([430, 810])
        outer.addWidget(splitter, 1)

        bar = QFrame(self)
        bar.setObjectName("glassCard")
        b_lay = QHBoxLayout(bar)
        b_lay.setContentsMargins(14, 9, 14, 9)
        b_lay.setSpacing(8)

        self._btn_start = QPushButton("▶  Calculate Distances", bar)
        self._btn_start.setProperty("variant", "primary")
        self._btn_start.clicked.connect(self._start)

        self._btn_stop = QPushButton("■  Stop", bar)
        self._btn_stop.setProperty("variant", "danger")
        self._btn_stop.setDisabled(True)
        self._btn_stop.clicked.connect(self._stop)

        self._btn_excel = QPushButton("📊  Export Excel", bar)
        self._btn_excel.setDisabled(True)
        self._btn_excel.clicked.connect(self._export_excel)

        self._btn_csv = QPushButton("📄  Export CSV", bar)
        self._btn_csv.setDisabled(True)
        self._btn_csv.clicked.connect(self._export_csv)

        self._eta_badge = EtaBadge(bar)
        b_lay.addWidget(self._btn_start)
        b_lay.addWidget(self._btn_stop)
        b_lay.addWidget(self._eta_badge)
        b_lay.addStretch(1)
        b_lay.addWidget(self._btn_excel)
        b_lay.addWidget(self._btn_csv)
        outer.addWidget(bar)

    def _focus_selected_route(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        row = self._model.rows()[index.row()]
        try:
            olat, olng = float(row["origin_lat"]), float(row["origin_lng"])
            dlat, dlng = float(row["dest_lat"]), float(row["dest_lng"])
        except Exception:
            return
        self.map.clear_overlays()
        label = str(row.get("pair_label") or f"Route #{index.row() + 1}")
        color = "#10B981" if "OSRM" in str(row.get("engine") or "") else "#0EA5E9"
        self.map.add_marker(olat, olng, f"{label} (Origin)", "#10B981")
        self.map.add_marker(dlat, dlng, f"{label} (Destination)", "#EF4444")
        self.map.add_route_polyline([[olat, olng], [dlat, dlng]], label, color)
        self.map.fit_all()

    def _parse_pasted(self) -> None:
        from utils.route_distance import parse_pasted_pairs

        text = self._paste_edit.toPlainText().strip()
        if not text:
            return
        self._rows = parse_pasted_pairs(text)
        self._model.set_rows(self._rows)
        self._update_kpis()
        show_toast(self.window(), f"Parsed {len(self._rows)} pair(s)", "info")

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Route Pairs File", "", "Supported (*.csv *.xlsx *.xls)"
        )
        if not path:
            return
        try:
            from utils.route_distance import load_pairs_from_file

            rows, warnings = load_pairs_from_file(path)
            self._rows = rows
            self._model.set_rows(rows)
            self._update_kpis()
            for w in warnings[:5]:
                self._log_drawer.append_log(w, "warn")
            show_toast(self.window(), f"Loaded {len(rows)} pair(s)", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Load Failed", str(exc))

    def _save_sample(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save Sample Route CSV", "sample_routes.csv", "CSV Files (*.csv)")
        if not path:
            return
        try:
            from utils.route_distance import create_sample_route_csv

            create_sample_route_csv(path)
            show_toast(self.window(), "Sample route CSV saved", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Failed", str(exc))

    def _start(self) -> None:
        if not self._rows and self._paste_edit.toPlainText().strip():
            self._parse_pasted()
        if not self._rows:
            QMessageBox.warning(self, "No Pairs", "Paste coordinate pairs or load a CSV/Excel file first.")
            return
        from utils.route_distance import RouteDistanceRunner

        self._btn_start.setDisabled(True)
        self._btn_stop.setDisabled(False)
        self._btn_excel.setDisabled(True)
        self._btn_csv.setDisabled(True)
        self._progress.setRange(0, len(self._rows))
        self._progress.setValue(0)
        self._progress.show()
        self._done_count = 0
        self._eta_badge.start(len(self._rows), "Routing")
        self.busy_changed.emit(True, f"Routing 0/{len(self._rows)}...")

        self._runner = RouteDistanceRunner(
            rows=self._rows,
            engine=self._engine_combo.currentText(),
            travel_mode=self._mode_combo.currentText(),
            fallback_to_gmaps=self._fallback_cb.isChecked(),
            workers=self._workers_spin.value(),
            headless=self._headless_cb.isChecked(),
            on_row_done=lambda idx, row: self._signals.row_done.emit(idx, row),
            on_log=lambda m, tag="normal": self._signals.log_message.emit(str(m), str(tag)),
            on_complete=lambda rs: self._signals.complete.emit(rs),
        )
        threading.Thread(target=self._runner.run, daemon=True).start()

    def _stop(self) -> None:
        if self._runner:
            self._runner.stop()
        self._btn_stop.setDisabled(True)

    def _on_row_done(self, idx: int, row: dict[str, Any]) -> None:
        self._model.update_row(idx, row)
        self._done_count = getattr(self, "_done_count", 0) + 1
        self._progress.setValue(self._done_count)
        self._eta_badge.update_progress(self._done_count, len(self._rows), "Routing")
        self.busy_changed.emit(True, f"Routing {self._done_count}/{len(self._rows)}...")
        self._update_kpis()

    def _on_log(self, msg: str, tag: str) -> None:
        self._log_drawer.append_log(msg, tag)

    def _on_complete(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows
        self._model.set_rows(rows)
        self._update_kpis()
        self._progress.hide()
        self._btn_start.setDisabled(False)
        self._btn_stop.setDisabled(True)
        self._btn_excel.setEnabled(bool(rows))
        self._btn_csv.setEnabled(bool(rows))
        if rows:
            try:
                from utils.db_handler import save_route_distance_results

                saved = save_route_distance_results(rows)
                self._log_drawer.append_log(f"Saved {saved} route distance result(s) to History.", "success")
            except Exception as exc:
                self._log_drawer.append_log(f"Could not save routes to History: {exc}", "warn")
        self.busy_changed.emit(False, "")
        self._eta_badge.finish("Done")
        self.status_changed.emit(f"Route distance finished ({len(rows)} pairs)")
        show_toast(self.window(), "Route distances calculated", "success")

    def _update_kpis(self) -> None:
        rows = self._model.rows()
        ok = sum(1 for r in rows if r.get("status") == "Success")
        fail = sum(1 for r in rows if r.get("status") not in ("", "Pending", "Success"))
        km = sum(float(r.get("distance_km") or 0.0) for r in rows if r.get("status") == "Success")
        self._kpi_total.set_value(len(rows))
        self._kpi_ok.set_value(ok)
        self._kpi_fail.set_value(fail)
        self._kpi_km.set_value(f"{km:.1f}")

    def _export_excel(self) -> None:
        from utils.excel_handler import get_user_downloads_dir
        from utils.route_distance import export_results_to_excel

        path, _ = QFileDialog.getSaveFileName(self, "Save Excel", get_user_downloads_dir(), "Excel Workbook (*.xlsx)")
        if not path:
            return
        try:
            export_results_to_excel(self._model.rows(), path)
            show_toast(self.window(), "Routes exported to Excel", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _export_csv(self) -> None:
        from utils.excel_handler import get_user_downloads_dir
        from utils.route_distance import export_results_to_csv

        path, _ = QFileDialog.getSaveFileName(self, "Save CSV", get_user_downloads_dir(), "CSV File (*.csv)")
        if not path:
            return
        try:
            export_results_to_csv(self._model.rows(), path)
            show_toast(self.window(), "Routes exported to CSV", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))

    def _copy_selected(self) -> None:
        sm = self._table.selectionModel()
        if not sm:
            return
        lines = []
        for idx in sm.selectedRows():
            r = self._model.rows()[idx.row()]
            lines.append(
                f"{r.get('pair_label') or ''}\t"
                f"{r.get('origin_lat','')},{r.get('origin_lng','')}\t"
                f"{r.get('dest_lat','')},{r.get('dest_lng','')}\t"
                f"{r.get('distance_km','')}\t"
                f"{r.get('duration_text','')}\t"
                f"{r.get('status','')}"
            )
        if lines:
            QGuiApplication.clipboard().setText("\n".join(lines))
            show_toast(self.window(), f"Copied {len(lines)} route(s)", "info")
