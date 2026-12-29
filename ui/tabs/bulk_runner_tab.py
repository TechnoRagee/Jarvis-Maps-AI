"""PySide6 Bulk Runner tab reusing utils.bulk_runner.BulkRunner."""

from __future__ import annotations

import os
import threading
import webbrowser
from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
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

from ui.theme import ACCENT_CYAN_LIGHT, DANGER, SUCCESS, WARNING
from ui.widgets.card import GlassCard, KpiPill
from ui.widgets.eta_badge import EtaBadge
from ui.widgets.log_drawer import LogDrawer
from ui.widgets.path_picker import PathDisplayEdit
from ui.widgets.toast import show_toast


_COLS: list[tuple[str, str, int]] = [
    ("idx", "#", 42),
    ("amenity", "Amenity", 130),
    ("area", "Area", 125),
    ("district", "District", 105),
    ("level", "Level", 70),
    ("limit", "Limit", 58),
    ("status", "Status", 95),
    ("found", "Found", 62),
]


class _BulkSignals(QObject):
    log_message = Signal(str, str)
    status_update = Signal(object, str)
    progress_update = Signal(int, int, float, float)
    done = Signal(list)


class _JobsTableModel(QAbstractTableModel):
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
            if key == "idx":
                return str(index.row() + 1)
            val = row.get(key)
            return "" if val is None else str(val)
        if role == Qt.ForegroundRole and key == "status":
            st = str(row.get("status") or "").lower()
            if "done" in st or "complete" in st or "success" in st:
                return QColor(SUCCESS)
            if "fail" in st or "error" in st:
                return QColor(DANGER)
            if "run" in st:
                return QColor(ACCENT_CYAN_LIGHT)
            return QColor(WARNING)
        if role == Qt.TextAlignmentRole and key in ("idx", "level", "limit", "status", "found"):
            return Qt.AlignCenter
        return None

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = [dict(r, status=r.get("status", "Pending"), found=r.get("found", 0)) for r in rows]
        self.endResetModel()

    def update_job(self, idx: int, status: str, found: int | None = None) -> None:
        if 0 <= idx < len(self._rows):
            self._rows[idx]["status"] = status
            if found is not None:
                self._rows[idx]["found"] = found
            self.dataChanged.emit(self.index(idx, 0), self.index(idx, len(_COLS) - 1))

    def rows(self) -> list[dict[str, Any]]:
        return self._rows


class BulkRunnerTab(QWidget):
    """Multi-job CSV runner with live per-job status and isolated run directories."""

    status_changed = Signal(str)
    busy_changed = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._jobs: list[dict[str, Any]] = []
        self._runner = None
        self._signals = _BulkSignals(self)
        self._signals.log_message.connect(self._on_log)
        self._signals.status_update.connect(self._on_status)
        self._signals.progress_update.connect(self._on_progress)
        self._signals.done.connect(self._on_done)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)

        splitter = QSplitter(Qt.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        # Left control rail
        left = QWidget(splitter)
        left.setMinimumWidth(270)
        left.setMaximumWidth(400)
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 8, 0)
        left_lay.setSpacing(10)

        c_csv = GlassCard("📄  Bulk Jobs CSV", "Load a CSV with amenity, area, district, level, limit", parent=left)
        self._csv_input = QLineEdit(c_csv)
        self._csv_input.setPlaceholderText("Select bulk_jobs.csv...")
        c_csv.body.addWidget(self._csv_input)

        row_csv = QHBoxLayout()
        row_csv.setSpacing(6)
        btn_load = QPushButton("Load CSV", c_csv)
        btn_load.setProperty("variant", "chip")
        btn_load.clicked.connect(self._load_csv)
        btn_sample = QPushButton("Create Sample", c_csv)
        btn_sample.setProperty("variant", "chip")
        btn_sample.clicked.connect(self._create_sample)
        row_csv.addWidget(btn_load)
        row_csv.addWidget(btn_sample)
        row_csv.addStretch(1)
        c_csv.body.addLayout(row_csv)
        left_lay.addWidget(c_csv)

        c_cfg = GlassCard("⚙️  Execution Settings", parent=left)
        self._out_input = PathDisplayEdit(
            os.path.abspath("bulk_output"),
            mode="dir",
            dialog_title="Select Bulk Output Folder",
            parent=c_cfg,
        )
        c_cfg.body.addWidget(self._out_input)

        br_row = QHBoxLayout()
        lbl_b = QLabel("Parallel Browsers:", c_cfg)
        lbl_b.setObjectName("mutedLabel")
        self._browsers_spin = QSpinBox(c_cfg)
        self._browsers_spin.setRange(1, 8)
        self._browsers_spin.setValue(2)
        br_row.addWidget(lbl_b)
        br_row.addStretch(1)
        br_row.addWidget(self._browsers_spin)
        c_cfg.body.addLayout(br_row)

        self._headless_cb = QCheckBox("Headless Mode (silent background browsers)", c_cfg)
        self._headless_cb.setChecked(True)
        c_cfg.body.addWidget(self._headless_cb)
        left_lay.addWidget(c_cfg)

        left_lay.addStretch(1)

        # Right jobs table
        right = QWidget(splitter)
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(10, 0, 0, 0)
        right_lay.setSpacing(10)

        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self._kpi_total = KpiPill("Jobs Loaded", "0", "#f8fafc", right)
        self._kpi_done = KpiPill("Completed", "0", SUCCESS, right)
        self._kpi_found = KpiPill("Records Found", "0", ACCENT_CYAN_LIGHT, right)
        for p in (self._kpi_total, self._kpi_done, self._kpi_found):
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

        self._model = _JobsTableModel(self)
        self._table = QTableView(tbl_card)
        self._table.setModel(self._model)
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(28)
        self._table.horizontalHeader().setStretchLastSection(True)
        for i, (_k, _l, w) in enumerate(_COLS):
            self._table.setColumnWidth(i, w)
        QShortcut(QKeySequence.Copy, self._table, self._copy_selected)
        tbl_card.body.addWidget(self._table, 1)
        right_lay.addWidget(tbl_card, 1)

        self._log_drawer = LogDrawer("Bulk Runner Log", right)
        right_lay.addWidget(self._log_drawer)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([350, 890])
        outer.addWidget(splitter, 1)

        # Bottom toolbar
        bar = QFrame(self)
        bar.setObjectName("glassCard")
        b_lay = QHBoxLayout(bar)
        b_lay.setContentsMargins(14, 9, 14, 9)
        b_lay.setSpacing(8)

        self._btn_start = QPushButton("▶  Run Bulk Jobs", bar)
        self._btn_start.setProperty("variant", "primary")
        self._btn_start.clicked.connect(self._start)

        self._btn_stop = QPushButton("■  Stop", bar)
        self._btn_stop.setProperty("variant", "danger")
        self._btn_stop.setDisabled(True)
        self._btn_stop.clicked.connect(self._stop)

        btn_open = QPushButton("📁  Open Output Folder", bar)
        btn_open.clicked.connect(self._open_output)

        self._eta_badge = EtaBadge(bar)
        b_lay.addWidget(self._btn_start)
        b_lay.addWidget(self._btn_stop)
        b_lay.addWidget(self._eta_badge)
        b_lay.addStretch(1)
        b_lay.addWidget(btn_open)
        outer.addWidget(bar)

    def _load_csv(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Bulk Jobs CSV", "", "CSV Files (*.csv)")
        if not path:
            return
        try:
            from utils.bulk_runner import load_jobs_safe

            jobs = load_jobs_safe(path)
            self._jobs = jobs
            self._csv_input.setText(path)
            self._model.set_rows(jobs)
            self._kpi_total.set_value(len(jobs))
            self._kpi_done.set_value(0)
            self._kpi_found.set_value(0)
            show_toast(self.window(), f"Loaded {len(jobs)} bulk job(s)", "success")
            self._log_drawer.append_log(f"Loaded {len(jobs)} job(s) from {path}", "info")
        except Exception as exc:
            QMessageBox.critical(self, "Load Failed", str(exc))

    def _create_sample(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save Sample CSV", "bulk_jobs_sample.csv", "CSV Files (*.csv)")
        if not path:
            return
        try:
            from utils.bulk_runner import create_sample_jobs_csv

            create_sample_jobs_csv(path)
            show_toast(self.window(), "Sample bulk_jobs CSV created", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Failed", str(exc))

    def _pick_output(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Select Output Folder", self._out_input.text())
        if folder:
            self._out_input.setText(folder)

    def _open_output(self) -> None:
        folder = self._out_input.text().strip() or "bulk_output"
        os.makedirs(folder, exist_ok=True)
        try:
            os.startfile(folder)  # type: ignore[attr-defined]
        except Exception:
            webbrowser.open(f"file:///{os.path.abspath(folder).replace(os.sep, '/')}")

    def _start(self) -> None:
        if not self._jobs:
            QMessageBox.warning(self, "No Jobs", "Please load a bulk jobs CSV first.")
            return
        from utils.bulk_runner import BulkRunner

        self._btn_start.setDisabled(True)
        self._btn_stop.setDisabled(False)
        self._progress.setRange(0, len(self._jobs))
        self._progress.setValue(0)
        self._progress.show()
        self._eta_badge.start(len(self._jobs), "Jobs")
        self.busy_changed.emit(True, f"Bulk: 0/{len(self._jobs)}...")

        self._runner = BulkRunner(
            jobs=list(self._jobs),
            max_browsers=self._browsers_spin.value(),
            output_dir=self._out_input.text().strip() or "bulk_output",
            headless=self._headless_cb.isChecked(),
            log_callback=lambda m, tag="normal": self._signals.log_message.emit(str(m), str(tag)),
            status_callback=lambda jid, st: self._signals.status_update.emit(jid, str(st)),
            progress_callback=lambda done, total, pct, eta: self._signals.progress_update.emit(
                int(done), int(total), float(pct), float(eta)
            ),
            done_callback=lambda res: self._signals.done.emit(list(res) if isinstance(res, list) else []),
        )
        try:
            self._runner.start(resume=False)
        except Exception as exc:
            self._progress.hide()
            self._btn_start.setDisabled(False)
            self._btn_stop.setDisabled(True)
            self.busy_changed.emit(False, "")
            self._log_drawer.append_log(f"Failed to start bulk run: {exc}", "error")
            self._log_drawer.set_expanded(True)
            QMessageBox.critical(self, "Bulk Runner Error", str(exc))

    def _stop(self) -> None:
        if self._runner and hasattr(self._runner, "stop"):
            self._runner.stop()
        self._btn_stop.setDisabled(True)
        if not self._runner or not getattr(self._runner, "_running", False):
            self._progress.hide()
            self._btn_start.setDisabled(False)
            self.busy_changed.emit(False, "")
            return
        self._log_drawer.append_log("Stopping bulk runner after current step...", "warn")

    def _on_log(self, msg: str, tag: str) -> None:
        self._log_drawer.append_log(msg, tag)

    def _on_status(self, job_id: Any, raw_status: str) -> None:
        raw = str(raw_status or "")
        parsed_found: int | None = None
        if "|" in raw:
            state, tail = raw.split("|", 1)
            state = state.strip()
            try:
                parsed_found = int(tail.strip())
            except ValueError:
                parsed_found = None
        else:
            state = raw.strip()
        rows = self._model.rows()
        for idx, job in enumerate(rows):
            if job.get("id") == job_id:
                found = parsed_found
                if found is None:
                    fallback = job.get("collected") if job.get("collected") is not None else job.get("total_found")
                    found = int(fallback) if isinstance(fallback, (int, float)) else None
                self._model.update_job(idx, state, found)
                break
        total_found = sum(int(r.get("found") or r.get("collected") or 0) for r in rows)
        self._kpi_found.set_value(total_found)
        self.status_changed.emit(f"Job {job_id}: {state}" + (f" ({parsed_found} found)" if parsed_found is not None else ""))

    def _on_progress(self, done: int, total: int, _pct: float, eta: float) -> None:
        from utils.bulk_runner import BulkRunner

        self._progress.setMaximum(max(1, total))
        self._progress.setValue(done)
        self._kpi_done.set_value(done)
        total_found = sum(int(r.get("found") or r.get("collected") or 0) for r in self._model.rows())
        self._kpi_found.set_value(total_found)
        self._eta_badge.update_progress(done, total, "Jobs")
        self.busy_changed.emit(True, f"Bulk: {done}/{total}...")

    def _on_done(self, results: list[Any]) -> None:
        self._progress.hide()
        self._btn_start.setDisabled(False)
        self._btn_stop.setDisabled(True)
        self.busy_changed.emit(False, "")
        self._eta_badge.finish("Done")
        total_found = max(
            len(results or []),
            sum(int(r.get("found") or r.get("collected") or 0) for r in self._model.rows()),
        )
        self._kpi_found.set_value(total_found)
        try:
            from utils.db_handler import save_bulk_runner_job

            saved = 0
            for job in self._model.rows():
                if isinstance(job, dict):
                    save_bulk_runner_job(job)
                    saved += 1
            if saved:
                self._log_drawer.append_log(f"Saved {saved} bulk job(s) to History.", "success")
        except Exception as exc:
            self._log_drawer.append_log(f"Could not save bulk jobs to History: {exc}", "warn")
        self.status_changed.emit(f"Bulk run finished ({total_found} records)")
        show_toast(self.window(), f"Bulk run finished — {total_found} record(s)", "success")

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
            show_toast(self.window(), f"Copied {len(lines)} job(s)", "info")
