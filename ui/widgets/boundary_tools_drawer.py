"""Collapsible GIS Studio drawer for Sync Boundaries and Merge GeoTIFF Satellite Maps."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import webbrowser
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ui.theme import SUCCESS, TEXT_MUTED, WARNING, svg_icon
from ui.widgets.card import GlassCard
from ui.widgets.toast import show_toast

_SYNC_STREAM_LOCK = threading.Lock()


class _ThreadRoutedStream:
    """Thread-keyed stdout/stderr multiplexer for frozen-build in-process sync calls."""

    def __init__(self, orig):
        self._orig = orig
        self._lock = threading.Lock()
        self._handlers: dict[int, Any] = {}

    def register(self, tid: int, cb) -> None:
        with self._lock:
            self._handlers[tid] = cb

    def unregister(self, tid: int) -> None:
        with self._lock:
            self._handlers.pop(tid, None)

    def write(self, text: str) -> int:
        tid = threading.get_ident()
        with self._lock:
            cb = self._handlers.get(tid)
        if cb is not None:
            cb(text)
            return len(text)
        return self._orig.write(text) if self._orig else len(text)

    def flush(self) -> None:
        if self._orig:
            try:
                self._orig.flush()
            except Exception:
                pass


class _DrawerSignals(QObject):
    log_message = Signal(str, str)
    busy_changed = Signal(bool, str)
    sync_finished = Signal(bool, int, str, bool)  # (apply, rc, out_dir, safe_passed)
    tiff_finished = Signal(bool, str, str)  # (ok, output_path, error_msg)
    enhance_finished = Signal(bool, str, str)  # (ok, output_path, error_msg)


class BoundaryToolsDrawer(QFrame):
    """Side drawer housing Sync Boundaries and Merge GeoTIFF Satellite Maps tools."""

    log_message = Signal(str, str)
    busy_changed = Signal(bool, str)

    def __init__(self, get_output_dir=None, parent=None):
        super().__init__(parent)
        self._get_output_dir = get_output_dir or (lambda: os.path.abspath("boundaries"))
        self._sync_files: list[str] = []
        self._sync_checked_key: tuple[str, ...] | None = None
        self._sync_output_dir = ""
        self._sync_running = False

        self._tiff_files: list[str] = []
        self._last_merged_tiff = ""
        self._tiff_running = False

        self._signals = _DrawerSignals(self)
        self._signals.log_message.connect(self.log_message.emit)
        self._signals.busy_changed.connect(self.busy_changed.emit)
        self._signals.sync_finished.connect(self._on_sync_finished)
        self._signals.tiff_finished.connect(self._on_tiff_finished)
        self._signals.enhance_finished.connect(self._on_enhance_finished)

        self.setObjectName("glassCard")
        self.setMinimumWidth(340)
        self.setMaximumWidth(450)
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Header strip
        hdr = QFrame(self)
        hdr.setStyleSheet("border-bottom: 1px solid #243044; background: #0B0F17;")
        h_lay = QHBoxLayout(hdr)
        h_lay.setContentsMargins(12, 8, 8, 8)
        title = QLabel("Boundary & GeoTIFF Tools", hdr)
        title.setStyleSheet("color: #F1F5F9; font-weight: 700; font-size: 12px; border: none;")
        btn_close = QPushButton("×", hdr)
        btn_close.setFixedSize(26, 26)
        btn_close.setCursor(Qt.PointingHandCursor)
        btn_close.setToolTip("Hide tools panel")
        btn_close.clicked.connect(self.hide)
        h_lay.addWidget(title, 1)
        h_lay.addWidget(btn_close)
        outer.addWidget(hdr)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget(scroll)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(10)

        # ── Card 1: Sync Boundaries ──────────────────────────────────────────
        c_sync = GlassCard("Sync Boundaries", "Check overlap/edges & export synced GeoJSONs", parent=inner)
        self._sync_count_lbl = QLabel("0 selected", c_sync)
        self._sync_count_lbl.setObjectName("hintLabel")
        c_sync.body.addWidget(self._sync_count_lbl)

        self._sync_list = QListWidget(c_sync)
        self._sync_list.setMinimumHeight(90)
        self._sync_list.setMaximumHeight(130)
        c_sync.body.addWidget(self._sync_list)

        sr1 = QHBoxLayout()
        sr1.setSpacing(6)
        btn_sel_gj = QPushButton("  Select GeoJSON", c_sync)
        btn_sel_gj.setIcon(svg_icon("file", TEXT_MUTED, 12))
        btn_sel_gj.clicked.connect(self._select_sync_files)
        btn_load_gj = QPushButton("  Load Folder", c_sync)
        btn_load_gj.setIcon(svg_icon("folder", TEXT_MUTED, 12))
        btn_load_gj.clicked.connect(self._load_sync_folder)
        btn_clr_gj = QPushButton("Clear", c_sync)
        btn_clr_gj.setProperty("variant", "danger")
        btn_clr_gj.clicked.connect(self._clear_sync)
        sr1.addWidget(btn_sel_gj, 1)
        sr1.addWidget(btn_load_gj, 1)
        sr1.addWidget(btn_clr_gj)
        c_sync.body.addLayout(sr1)

        sr2 = QHBoxLayout()
        sr2.setSpacing(6)
        self._btn_safety = QPushButton("  Safety Check", c_sync)
        self._btn_safety.setIcon(svg_icon("shield", WARNING, 12))
        self._btn_safety.clicked.connect(lambda: self._run_sync(apply=False))
        self._btn_sync_export = QPushButton("  Sync & Export", c_sync)
        self._btn_sync_export.setIcon(svg_icon("check", "#FFFFFF", 12))
        self._btn_sync_export.setProperty("variant", "primary")
        self._btn_sync_export.setDisabled(True)
        self._btn_sync_export.clicked.connect(lambda: self._run_sync(apply=True))
        self._btn_sync_open = QPushButton("Open", c_sync)
        self._btn_sync_open.setDisabled(True)
        self._btn_sync_open.clicked.connect(self._open_sync_output)
        sr2.addWidget(self._btn_safety, 1)
        sr2.addWidget(self._btn_sync_export, 1)
        sr2.addWidget(self._btn_sync_open)
        c_sync.body.addLayout(sr2)

        self._sync_status_lbl = QLabel("Select 2+ GeoJSON files, then run Safety Check.", c_sync)
        self._sync_status_lbl.setObjectName("hintLabel")
        self._sync_status_lbl.setWordWrap(True)
        c_sync.body.addWidget(self._sync_status_lbl)
        lay.addWidget(c_sync)

        # ── Card 2: Merge GeoTIFF Satellite Maps ─────────────────────────────
        c_tiff = GlassCard("Merge GeoTIFF Satellite Maps", "Stitch satellite GeoTIFF tiles into one mosaic", parent=inner)
        self._tiff_count_lbl = QLabel("0 selected", c_tiff)
        self._tiff_count_lbl.setObjectName("hintLabel")
        c_tiff.body.addWidget(self._tiff_count_lbl)

        self._tiff_list = QListWidget(c_tiff)
        self._tiff_list.setMinimumHeight(90)
        self._tiff_list.setMaximumHeight(130)
        c_tiff.body.addWidget(self._tiff_list)

        tr1 = QHBoxLayout()
        tr1.setSpacing(6)
        btn_sel_tif = QPushButton("  Select GeoTIFFs", c_tiff)
        btn_sel_tif.setIcon(svg_icon("file", TEXT_MUTED, 12))
        btn_sel_tif.clicked.connect(self._select_tiff_files)
        btn_load_tif = QPushButton("  Load Folder", c_tiff)
        btn_load_tif.setIcon(svg_icon("folder", TEXT_MUTED, 12))
        btn_load_tif.clicked.connect(self._load_tiff_folder)
        btn_clr_tif = QPushButton("Clear", c_tiff)
        btn_clr_tif.setProperty("variant", "danger")
        btn_clr_tif.clicked.connect(self._clear_tiffs)
        tr1.addWidget(btn_sel_tif, 1)
        tr1.addWidget(btn_load_tif, 1)
        tr1.addWidget(btn_clr_tif)
        c_tiff.body.addLayout(tr1)

        tr2 = QHBoxLayout()
        tr2.setSpacing(6)
        self._btn_merge = QPushButton("  Merge GeoTIFFs", c_tiff)
        self._btn_merge.setIcon(svg_icon("layers", "#FFFFFF", 12))
        self._btn_merge.setProperty("variant", "success")
        self._btn_merge.clicked.connect(self._run_merge_geotiffs)
        self._btn_enhance = QPushButton("Enhance Lines", c_tiff)
        self._btn_enhance.clicked.connect(self._run_enhance_lines)
        self._btn_open_merged = QPushButton("Open Merged", c_tiff)
        self._btn_open_merged.setDisabled(True)
        self._btn_open_merged.clicked.connect(self._open_merged_tiff)
        tr2.addWidget(self._btn_merge, 1)
        tr2.addWidget(self._btn_enhance)
        tr2.addWidget(self._btn_open_merged)
        c_tiff.body.addLayout(tr2)

        blend_lbl = QLabel("Seam Blend:", c_tiff)
        blend_lbl.setObjectName("mutedLabel")
        c_tiff.body.addWidget(blend_lbl)

        self._blend_group = QButtonGroup(self)
        self._blend_radios: dict[str, QRadioButton] = {}
        b_row = QHBoxLayout()
        b_row.setSpacing(6)
        for key, lbl in (
            ("feather", "Feathering"),
            ("average", "Average"),
            ("replace", "Overlay Top"),
        ):
            rb = QRadioButton(lbl, c_tiff)
            if key == "feather":
                rb.setChecked(True)
            self._blend_group.addButton(rb)
            self._blend_radios[key] = rb
            b_row.addWidget(rb)
        c_tiff.body.addLayout(b_row)

        self._vivid_cb = QCheckBox("High-Contrast Vivid Lines", c_tiff)
        self._vivid_cb.setChecked(True)
        c_tiff.body.addWidget(self._vivid_cb)

        self._tiff_status_lbl = QLabel("Select 2+ GeoTIFF files to merge (or 1+ to Enhance Lines).", c_tiff)
        self._tiff_status_lbl.setObjectName("hintLabel")
        self._tiff_status_lbl.setWordWrap(True)
        c_tiff.body.addWidget(self._tiff_status_lbl)
        lay.addWidget(c_tiff)

        lay.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

    # ── Helpers ──────────────────────────────────────────────────────────────
    @staticmethod
    def _open_path(path: str) -> None:
        if not path:
            return
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            webbrowser.open(f"file:///{os.path.abspath(path).replace(os.sep, '/')}")

    def _current_blend_mode(self) -> str:
        for key, rb in self._blend_radios.items():
            if rb.isChecked():
                return key
        return "feather"

    # ── Sync Boundaries Actions ──────────────────────────────────────────────
    def _refresh_sync_list(self) -> None:
        self._sync_list.clear()
        for p in self._sync_files:
            self._sync_list.addItem(os.path.basename(p))
        self._sync_count_lbl.setText(f"{len(self._sync_files)} selected")
        cur_key = tuple(self._sync_files)
        if self._sync_checked_key != cur_key:
            self._btn_sync_export.setDisabled(True)
            if self._sync_checked_key is not None:
                self._sync_status_lbl.setText("Files changed — run Safety Check again.")
                self._sync_status_lbl.setStyleSheet(f"color: {WARNING}; font-size: 11px;")

    def _select_sync_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select GeoJSON Boundaries", self._get_output_dir(), "GeoJSON (*.geojson *.json)"
        )
        if not files:
            return
        existing = set(self._sync_files)
        for f in files:
            af = os.path.abspath(f)
            if af not in existing:
                self._sync_files.append(af)
                existing.add(af)
        self._refresh_sync_list()

    def _load_sync_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Load Folder with GeoJSONs", self._get_output_dir())
        if not folder:
            return
        added = 0
        existing = set(self._sync_files)
        for fn in sorted(os.listdir(folder)):
            if fn.lower().endswith(".geojson"):
                af = os.path.abspath(os.path.join(folder, fn))
                if af not in existing:
                    self._sync_files.append(af)
                    existing.add(af)
                    added += 1
        self._refresh_sync_list()
        show_toast(self.window(), f"Loaded {added} GeoJSON file(s)", "info" if added else "warning")

    def _clear_sync(self) -> None:
        self._sync_files.clear()
        self._sync_checked_key = None
        self._sync_output_dir = ""
        self._btn_sync_open.setDisabled(True)
        self._refresh_sync_list()
        self._sync_status_lbl.setText("Select 2+ GeoJSON files, then run Safety Check.")
        self._sync_status_lbl.setStyleSheet("")

    def _run_sync(self, apply: bool) -> None:
        if self._sync_running:
            return
        if len(self._sync_files) < 2:
            QMessageBox.warning(self, "Select Files", "Please select at least 2 GeoJSON boundary files.")
            return
        cur_key = tuple(self._sync_files)
        if apply and self._sync_checked_key != cur_key:
            QMessageBox.warning(self, "Safety Check Required", "Run Safety Check before Sync & Export.")
            return

        base_out = self._get_output_dir() or "boundaries"
        out_dir = os.path.join(base_out, "synced_boundaries")
        os.makedirs(out_dir, exist_ok=True)
        selected = list(self._sync_files)

        self._sync_running = True
        self._btn_safety.setDisabled(True)
        self._btn_sync_export.setDisabled(True)
        mode_lbl = "Syncing & exporting" if apply else "Running Safety Check"
        self._signals.busy_changed.emit(True, f"{mode_lbl} ({len(selected)} files)...")
        self._signals.log_message.emit(f"{mode_lbl} on {len(selected)} GeoJSON file(s)...", "info")

        def _worker() -> None:
            safe_passed = False
            synced_dir = out_dir
            rc = -1

            def _handle_line(raw_line: str) -> None:
                nonlocal safe_passed, synced_dir
                line = raw_line.rstrip("\r\n")
                if not line:
                    return
                upper = line.upper()
                if "SAFE TO APPLY" in upper or "SAFETY CHECK PASSED" in upper:
                    safe_passed = True
                    lvl = "success"
                elif "BLOCKED FOR SAFETY" in upper or upper.startswith("ERROR") or "TRACEBACK" in upper:
                    lvl = "error"
                elif "WARNING" in upper or "CHANGED TOO MUCH" in upper:
                    lvl = "warn"
                elif "CREATED:" in upper:
                    lvl = "success"
                else:
                    lvl = "info"
                if line.startswith("Output folder:"):
                    synced_dir = line.split(":", 1)[1].strip() or synced_dir
                self._signals.log_message.emit(line, lvl)

            cli_args = [*selected, "--output-dir", out_dir]
            if apply:
                cli_args.append("--apply")

            script_path = os.path.abspath(
                os.path.join(os.path.dirname(__file__), "..", "..", "sync_boundaries.py")
            )
            try:
                if not getattr(sys, "frozen", False) and os.path.isfile(script_path):
                    # Process-isolated execution: thread-safe stdout/stderr capture with live streaming.
                    env = os.environ.copy()
                    env["PYTHONUNBUFFERED"] = "1"
                    proc = subprocess.Popen(
                        [sys.executable, "-u", script_path, *cli_args],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                        env=env,
                        cwd=os.path.dirname(script_path),
                    )
                    if proc.stdout is not None:
                        for line in proc.stdout:
                            _handle_line(line)
                    rc = proc.wait()
                else:
                    # Frozen-build fallback: thread-local stream multiplexer avoids clobbering other threads.
                    import sync_boundaries

                    buf = {"text": ""}

                    def _emit_chunk(chunk: str) -> None:
                        buf["text"] += chunk
                        while "\n" in buf["text"]:
                            line, buf["text"] = buf["text"].split("\n", 1)
                            _handle_line(line)

                    tid = threading.get_ident()
                    with _SYNC_STREAM_LOCK:
                        if not isinstance(sys.stdout, _ThreadRoutedStream):
                            sys.stdout = _ThreadRoutedStream(sys.stdout)  # type: ignore[assignment]
                        if not isinstance(sys.stderr, _ThreadRoutedStream):
                            sys.stderr = _ThreadRoutedStream(sys.stderr)  # type: ignore[assignment]
                        sys.stdout.register(tid, _emit_chunk)  # type: ignore[union-attr]
                        sys.stderr.register(tid, _emit_chunk)  # type: ignore[union-attr]
                    try:
                        rc = sync_boundaries.main(cli_args)
                        if buf["text"].strip():
                            _handle_line(buf["text"])
                    finally:
                        with _SYNC_STREAM_LOCK:
                            if hasattr(sys.stdout, "unregister"):
                                sys.stdout.unregister(tid)  # type: ignore[union-attr]
                            if hasattr(sys.stderr, "unregister"):
                                sys.stderr.unregister(tid)  # type: ignore[union-attr]
            except Exception as exc:
                self._signals.log_message.emit(f"Sync Boundaries error: {exc}", "error")
                rc = -1
            self._signals.sync_finished.emit(apply, int(rc), synced_dir, bool(safe_passed))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_sync_finished(self, apply: bool, rc: int, out_dir: str, safe_passed: bool) -> None:
        self._sync_running = False
        self._btn_safety.setDisabled(False)
        self._signals.busy_changed.emit(False, "")
        self._sync_output_dir = out_dir

        if not apply:
            if rc == 0 and safe_passed:
                self._sync_checked_key = tuple(self._sync_files)
                self._btn_sync_export.setDisabled(False)
                self._sync_status_lbl.setText("Safety check passed — ready to Sync & Export.")
                self._sync_status_lbl.setStyleSheet(f"color: {SUCCESS}; font-size: 11px;")
                show_toast(self.window(), "Safety check passed", "success")
            else:
                self._sync_checked_key = None
                self._btn_sync_export.setDisabled(True)
                self._sync_status_lbl.setText("Safety check blocked or failed — review log drawer.")
                self._sync_status_lbl.setStyleSheet("color: #EF4444; font-size: 11px;")
                show_toast(self.window(), "Safety check failed — see log", "warning")
        else:
            if rc == 0:
                self._btn_sync_open.setEnabled(True)
                self._sync_status_lbl.setText(f"Synced & exported to: {os.path.basename(out_dir)}")
                self._sync_status_lbl.setStyleSheet(f"color: {SUCCESS}; font-size: 11px;")
                show_toast(self.window(), "Boundaries synced & exported", "success")
            else:
                self._sync_status_lbl.setText("Sync & Export failed — review log drawer.")
                self._sync_status_lbl.setStyleSheet("color: #EF4444; font-size: 11px;")
                show_toast(self.window(), "Sync & Export failed", "error")

    def _open_sync_output(self) -> None:
        path = self._sync_output_dir or os.path.join(self._get_output_dir(), "synced_boundaries")
        if os.path.exists(path):
            self._open_path(path)
        else:
            show_toast(self.window(), "Synced output folder not found yet", "warning")

    # ── Merge GeoTIFF Actions ────────────────────────────────────────────────
    def _refresh_tiff_list(self) -> None:
        self._tiff_list.clear()
        for p in self._tiff_files:
            self._tiff_list.addItem(os.path.basename(p))
        self._tiff_count_lbl.setText(f"{len(self._tiff_files)} selected")

    def _select_tiff_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self, "Select GeoTIFF Files", self._get_output_dir(), "GeoTIFF (*.tif *.tiff)"
        )
        if not files:
            return
        existing = set(self._tiff_files)
        for f in files:
            af = os.path.abspath(f)
            if af not in existing:
                self._tiff_files.append(af)
                existing.add(af)
        self._refresh_tiff_list()

    def _load_tiff_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Load Folder with GeoTIFFs", self._get_output_dir())
        if not folder:
            return
        added = 0
        existing = set(self._tiff_files)
        for fn in sorted(os.listdir(folder)):
            if fn.lower().endswith((".tif", ".tiff")):
                af = os.path.abspath(os.path.join(folder, fn))
                if af not in existing:
                    self._tiff_files.append(af)
                    existing.add(af)
                    added += 1
        self._refresh_tiff_list()
        show_toast(self.window(), f"Loaded {added} GeoTIFF file(s)", "info" if added else "warning")

    def _clear_tiffs(self) -> None:
        self._tiff_files.clear()
        self._refresh_tiff_list()
        self._tiff_status_lbl.setText("Select 2+ GeoTIFF files to merge (or 1+ to Enhance Lines).")
        self._tiff_status_lbl.setStyleSheet("")

    def _run_merge_geotiffs(self) -> None:
        if self._tiff_running:
            return
        if len(self._tiff_files) < 2:
            QMessageBox.warning(self, "Select Files", "Please select at least 2 GeoTIFF files to merge.")
            return
        default_out = os.path.join(self._get_output_dir() or "boundaries", "merged_satellite.tif")
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Save Merged GeoTIFF", default_out, "GeoTIFF (*.tif *.tiff)"
        )
        if not out_path:
            return

        inputs = list(self._tiff_files)
        blend_mode = self._current_blend_mode()
        enhance_lines = self._vivid_cb.isChecked()

        self._tiff_running = True
        self._btn_merge.setDisabled(True)
        self._btn_enhance.setDisabled(True)
        self._signals.busy_changed.emit(True, f"Merging {len(inputs)} GeoTIFFs...")
        self._signals.log_message.emit(
            f"Merging {len(inputs)} GeoTIFF(s) [blend={blend_mode}, enhance_lines={enhance_lines}]...", "info"
        )

        def _worker() -> None:
            try:
                from utils.geotiff_merger import merge_geotiffs

                res = merge_geotiffs(
                    input_paths=inputs,
                    output_path=out_path,
                    blend_mode=blend_mode,
                    enhance_lines=enhance_lines,
                    log=lambda m: self._signals.log_message.emit(str(m), "info"),
                )
                saved = str(res.get("output_path") or out_path) if isinstance(res, dict) else out_path
                self._signals.tiff_finished.emit(True, saved, "")
            except Exception as exc:
                self._signals.log_message.emit(f"GeoTIFF merge error: {exc}", "error")
                self._signals.tiff_finished.emit(False, "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_tiff_finished(self, ok: bool, out_path: str, err: str) -> None:
        self._tiff_running = False
        self._btn_merge.setDisabled(False)
        self._btn_enhance.setDisabled(False)
        self._signals.busy_changed.emit(False, "")
        if ok and out_path:
            self._last_merged_tiff = out_path
            self._btn_open_merged.setEnabled(True)
            self._tiff_status_lbl.setText(f"Merged saved: {os.path.basename(out_path)}")
            self._tiff_status_lbl.setStyleSheet(f"color: {SUCCESS}; font-size: 11px;")
            show_toast(self.window(), "GeoTIFF merge completed", "success")
        else:
            self._tiff_status_lbl.setText(f"Merge failed: {err or 'see log'}")
            self._tiff_status_lbl.setStyleSheet("color: #EF4444; font-size: 11px;")
            show_toast(self.window(), "GeoTIFF merge failed", "error")

    def _run_enhance_lines(self) -> None:
        if self._tiff_running:
            return
        src = self._last_merged_tiff or (self._tiff_files[0] if self._tiff_files else "")
        if not src or not os.path.isfile(src):
            picked, _ = QFileDialog.getOpenFileName(
                self, "Select GeoTIFF to Enhance", self._get_output_dir(), "GeoTIFF (*.tif *.tiff)"
            )
            if not picked:
                return
            src = picked

        self._tiff_running = True
        self._btn_merge.setDisabled(True)
        self._btn_enhance.setDisabled(True)
        self._signals.busy_changed.emit(True, "Enhancing GeoTIFF lines...")
        self._signals.log_message.emit(f"Enhancing lines on {os.path.basename(src)}...", "info")

        def _worker() -> None:
            try:
                from utils.geotiff_merger import enhance_geotiff_lines

                out = enhance_geotiff_lines(
                    input_path=src,
                    logger=lambda m: self._signals.log_message.emit(str(m), "info"),
                )
                self._signals.enhance_finished.emit(True, str(out), "")
            except Exception as exc:
                self._signals.log_message.emit(f"Enhance Lines error: {exc}", "error")
                self._signals.enhance_finished.emit(False, "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_enhance_finished(self, ok: bool, out_path: str, err: str) -> None:
        self._tiff_running = False
        self._btn_merge.setDisabled(False)
        self._btn_enhance.setDisabled(False)
        self._signals.busy_changed.emit(False, "")
        if ok and out_path:
            self._last_merged_tiff = out_path
            self._btn_open_merged.setEnabled(True)
            self._tiff_status_lbl.setText(f"Enhanced saved: {os.path.basename(out_path)}")
            self._tiff_status_lbl.setStyleSheet(f"color: {SUCCESS}; font-size: 11px;")
            show_toast(self.window(), "GeoTIFF lines enhanced", "success")
        else:
            self._tiff_status_lbl.setText(f"Enhance failed: {err or 'see log'}")
            self._tiff_status_lbl.setStyleSheet("color: #EF4444; font-size: 11px;")
            show_toast(self.window(), "Enhance Lines failed", "error")

    def _open_merged_tiff(self) -> None:
        if self._last_merged_tiff and os.path.exists(self._last_merged_tiff):
            self._open_path(self._last_merged_tiff)
        else:
            show_toast(self.window(), "No merged GeoTIFF available yet", "warning")
