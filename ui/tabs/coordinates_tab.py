"""PySide6 Coordinates Extractor tab reusing automation.maps_bot."""

from __future__ import annotations

import os
import webbrowser
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QThread, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ui.theme import DANGER, SUCCESS
from ui.widgets.card import GlassCard, KpiPill
from ui.widgets.eta_badge import EtaBadge
from ui.widgets.log_drawer import LogDrawer
from ui.widgets.toast import show_toast
from ui.workers import CoordinatesWorker


_COLS: list[tuple[str, str, int]] = [
    ("place", "Place / Query", 210),
    ("status", "Status", 90),
    ("latitude", "Latitude", 105),
    ("longitude", "Longitude", 105),
    ("address", "Address", 290),
    ("error", "Error / Note", 170),
]


class _CoordsTableModel(QAbstractTableModel):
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
        if role == Qt.ForegroundRole and key == "status":
            st = str(row.get("status") or "")
            return QColor(SUCCESS if st == "Success" else DANGER)
        if role == Qt.TextAlignmentRole and key in ("status", "latitude", "longitude"):
            return Qt.AlignCenter
        return None

    def append_row(self, row: dict[str, Any]) -> None:
        pos = len(self._rows)
        self.beginInsertRows(QModelIndex(), pos, pos)
        self._rows.append(row)
        self.endInsertRows()

    def clear(self) -> None:
        self.beginResetModel()
        self._rows = []
        self.endResetModel()

    def get_row(self, idx: int) -> dict[str, Any] | None:
        return self._rows[idx] if 0 <= idx < len(self._rows) else None

    def rows(self) -> list[dict[str, Any]]:
        return self._rows


class CoordinatesTab(QWidget):
    """Batch coordinate extraction tab with Glassmorphism controls and live table."""

    status_changed = Signal(str)
    busy_changed = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: CoordinatesWorker | None = None
        self._running = False
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        # Left input card
        left = QWidget(splitter)
        left.setMinimumWidth(270)
        left.setMaximumWidth(420)
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 8, 0)
        left_lay.setSpacing(10)

        card_in = GlassCard(
            "📍  Locations Queue",
            "Enter one place/address per line, or load a .txt / .csv / .xlsx file",
            parent=left,
        )
        self._quick_input = QLineEdit(card_in)
        self._quick_input.setPlaceholderText("Quick add location & press Enter...")
        self._quick_input.returnPressed.connect(self._quick_add)
        card_in.body.addWidget(self._quick_input)

        self._queue_edit = QPlainTextEdit(card_in)
        self._queue_edit.setPlaceholderText("Connaught Place, New Delhi\nIndia Gate, New Delhi\nSaket Metro Station, Delhi")
        self._queue_edit.setStyleSheet(
            "QPlainTextEdit { background:#131827; border:1px solid rgba(148,163,184,0.18); "
            "border-radius:9px; color:#f8fafc; font-family:'Consolas'; font-size:11px; padding:8px; }"
        )
        card_in.body.addWidget(self._queue_edit, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        btn_load = QPushButton("Load File", card_in)
        btn_load.setProperty("variant", "chip")
        btn_load.clicked.connect(self._load_file)
        btn_clear = QPushButton("Clear Queue", card_in)
        btn_clear.setProperty("variant", "chip")
        btn_clear.clicked.connect(self._queue_edit.clear)
        btn_row.addWidget(btn_load)
        btn_row.addWidget(btn_clear)
        btn_row.addStretch(1)
        card_in.body.addLayout(btn_row)

        self._headless_cb = QCheckBox("Headless Mode (silent background browser)", card_in)
        self._headless_cb.setChecked(True)
        card_in.body.addWidget(self._headless_cb)
        left_lay.addWidget(card_in, 1)

        # Right results panel
        right = QWidget(splitter)
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(10, 0, 0, 0)
        right_lay.setSpacing(10)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self._kpi_total = KpiPill("Processed", "0", "#f8fafc", right)
        self._kpi_ok = KpiPill("Found", "0", SUCCESS, right)
        self._kpi_fail = KpiPill("Failed", "0", DANGER, right)
        for p in (self._kpi_total, self._kpi_ok, self._kpi_fail):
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

        self._model = _CoordsTableModel(self)
        self._table = QTableView(tbl_card)
        self._table.setModel(self._model)
        self._table.setAlternatingRowColors(True)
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

        self._log_drawer = LogDrawer("Coordinates Log", right)
        right_lay.addWidget(self._log_drawer)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([360, 880])
        outer.addWidget(splitter, 1)

        # Bottom action bar
        bar = QFrame(self)
        bar.setObjectName("glassCard")
        b_lay = QHBoxLayout(bar)
        b_lay.setContentsMargins(14, 9, 14, 9)
        b_lay.setSpacing(8)

        self._btn_start = QPushButton("▶  Extract Coordinates", bar)
        self._btn_start.setProperty("variant", "primary")
        self._btn_start.setCursor(Qt.PointingHandCursor)
        self._btn_start.clicked.connect(self._start)

        self._btn_stop = QPushButton("■  Stop", bar)
        self._btn_stop.setProperty("variant", "danger")
        self._btn_stop.setDisabled(True)
        self._btn_stop.clicked.connect(self._stop)

        self._btn_export = QPushButton("📊  Export Excel", bar)
        self._btn_export.setDisabled(True)
        self._btn_export.clicked.connect(self._export_excel)

        self._eta_badge = EtaBadge(bar)
        b_lay.addWidget(self._btn_start)
        b_lay.addWidget(self._btn_stop)
        b_lay.addWidget(self._eta_badge)
        b_lay.addStretch(1)
        b_lay.addWidget(self._btn_export)
        outer.addWidget(bar)

    def _quick_add(self) -> None:
        text = self._quick_input.text().strip()
        if text:
            self._queue_edit.appendPlainText(text)
            self._quick_input.clear()

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Locations File", "", "Supported (*.txt *.csv *.xlsx *.xls)"
        )
        if not path:
            return
        try:
            ext = os.path.splitext(path)[1].lower()
            items: list[str] = []
            if ext == ".txt":
                with open(path, "r", encoding="utf-8-sig", errors="replace") as f:
                    items = [ln.strip() for ln in f if ln.strip()]
            elif ext in (".csv", ".xlsx", ".xls"):
                import pandas as pd

                df = pd.read_csv(path) if ext == ".csv" else pd.read_excel(path)
                if len(df.columns) > 0:
                    col = df.columns[0]
                    items = [str(v).strip() for v in df[col].dropna() if str(v).strip()]
            if items:
                self._queue_edit.setPlainText("\n".join(items))
                show_toast(self.window(), f"Loaded {len(items)} location(s)", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Load Failed", str(exc))

    def _queries(self) -> list[str]:
        return [ln.strip() for ln in self._queue_edit.toPlainText().splitlines() if ln.strip()]

    def _start(self) -> None:
        queries = self._queries()
        if not queries:
            QMessageBox.warning(self, "No Locations", "Add at least one location or load a file.")
            return
        self._model.clear()
        self._update_kpis()
        self._btn_start.setDisabled(True)
        self._btn_stop.setDisabled(False)
        self._btn_export.setDisabled(True)
        self._progress.setRange(0, len(queries))
        self._progress.setValue(0)
        self._progress.show()
        self._running = True
        self._eta_badge.start(len(queries), "Geocoding")
        self.busy_changed.emit(True, f"Geocoding 0/{len(queries)}...")
        self.status_changed.emit(f"Extracting coordinates for {len(queries)} location(s)...")

        self._thread = QThread(self)
        self._worker = CoordinatesWorker(queries, headless=self._headless_cb.isChecked())
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.log_message.connect(self._log_drawer.append_log)
        self._worker.row_ready.connect(self._on_row)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_finished)
        self._worker.finished.connect(self._thread.quit)
        self._thread.start()

    def _stop(self) -> None:
        if self._worker:
            self._worker.stop()
        self._btn_stop.setDisabled(True)

    def _on_row(self, row: dict[str, Any]) -> None:
        self._model.append_row(row)
        self._update_kpis()

    def _on_progress(self, done: int, total: int) -> None:
        self._progress.setValue(done)
        self._eta_badge.update_progress(done, total, "Geocoding")
        self.busy_changed.emit(True, f"Geocoding {done}/{total}...")

    def _on_finished(self, results: list[dict[str, Any]], stopped: bool) -> None:
        self._running = False
        self._progress.hide()
        self._btn_start.setDisabled(False)
        self._btn_stop.setDisabled(True)
        self._btn_export.setEnabled(any(r.get("status") == "Success" for r in results))
        self.busy_changed.emit(False, "")
        self._eta_badge.finish("Stopped" if stopped else "Done")
        ok = sum(1 for r in results if r.get("status") == "Success")
        msg = f"{'Stopped' if stopped else 'Finished'}: {ok}/{len(results)} coordinates found"
        self.status_changed.emit(msg)
        show_toast(self.window(), msg, "warning" if stopped else "success")

    def _update_kpis(self) -> None:
        rows = self._model.rows()
        ok = sum(1 for r in rows if r.get("status") == "Success")
        self._kpi_total.set_value(len(rows))
        self._kpi_ok.set_value(ok)
        self._kpi_fail.set_value(len(rows) - ok)

    def _copy_selected(self) -> None:
        sm = self._table.selectionModel()
        if not sm:
            return
        lines = []
        for idx in sm.selectedRows():
            r = self._model.get_row(idx.row())
            if r:
                lines.append("\t".join(str(r.get(k) or "") for k, _l, _w in _COLS))
        if lines:
            QGuiApplication.clipboard().setText("\n".join(lines))
            show_toast(self.window(), f"Copied {len(lines)} row(s)", "info")

    def _context_menu(self, pos) -> None:
        sm = self._table.selectionModel()
        if not sm or not sm.selectedRows():
            return
        r = self._model.get_row(sm.selectedRows()[0].row())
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
        ok_rows = [r for r in self._model.rows() if r.get("status") == "Success"]
        if not ok_rows:
            return
        from utils.excel_handler import get_user_downloads_dir, save_to_excel

        path, _ = QFileDialog.getSaveFileName(self, "Save Excel", get_user_downloads_dir(), "Excel Workbook (*.xlsx)")
        if not path:
            return
        try:
            save_to_excel(ok_rows, path)
            show_toast(self.window(), "Coordinates exported to Excel", "success")
            self._log_drawer.append_log(f"Exported Excel: {path}", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Export Failed", str(exc))
