"""Boundary Tracer — full-bleed Google Maps-style Leaflet map canvas + floating UI."""

from __future__ import annotations

import json
import os
import webbrowser
from typing import Any

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.map.map_widget import MapCanvasWidget
from ui.theme import DANGER, SUCCESS, TEXT_MUTED, svg_icon
from ui.widgets.boundary_tools_drawer import BoundaryToolsDrawer
from ui.widgets.eta_badge import EtaBadge
from ui.widgets.path_picker import PathDisplayEdit
from ui.widgets.toast import show_toast
from ui.workers import BoundaryTraceWorker


class BoundaryTracerTab(QWidget):
    """Map-first Boundary Tracer powered by QWebEngineView + QWebChannel + Leaflet 1.9.4."""

    status_changed = Signal(str)
    busy_changed = Signal(bool, str)
    kpis_changed = Signal(list)
    log_message = Signal(str, str)

    def __init__(self, get_headless=None, parent=None):
        super().__init__(parent)
        self._get_headless = get_headless or (lambda: True)
        self._queries: list[str] = []
        self._results_by_name: dict[str, dict[str, Any]] = {}
        self._thread: QThread | None = None
        self._worker: BoundaryTraceWorker | None = None
        self._running = False

        self._build_ui()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Main row: edge-to-edge map canvas + collapsible Sync/GeoTIFF drawer
        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(0)

        self.map = MapCanvasWidget(show_queue=True, show_results=True, parent=self)
        self.map.bridge.area_added.connect(self._on_js_area_added)
        self.map.bridge.area_removed.connect(self._on_js_area_removed)
        self.map.bridge.trace_requested.connect(self._on_js_trace)
        self.map.bridge.stop_requested.connect(self._stop)
        self.map.bridge.load_file_requested.connect(self._load_file)
        self.map.bridge.queue_cleared.connect(self._on_js_cleared)
        self.map.bridge.export_requested.connect(self._on_export_requested)
        body_row.addWidget(self.map, 1)

        self.tools_drawer = BoundaryToolsDrawer(
            get_output_dir=lambda: self._out_picker.path() or os.path.abspath("boundaries"),
            parent=self,
        )
        self.tools_drawer.log_message.connect(self.log_message.emit)
        self.tools_drawer.busy_changed.connect(self.busy_changed.emit)
        self.tools_drawer.hide()
        body_row.addWidget(self.tools_drawer)
        outer.addLayout(body_row, 1)

        # Compact contextual footer bar
        bar = QFrame(self)
        bar.setObjectName("statusBar")
        b_lay = QHBoxLayout(bar)
        b_lay.setContentsMargins(12, 6, 12, 6)
        b_lay.setSpacing(8)

        self._btn_trace = QPushButton("  Trace Boundaries", bar)
        self._btn_trace.setIcon(svg_icon("play", "#FFFFFF", 13))
        self._btn_trace.setProperty("variant", "primary")
        self._btn_trace.setCursor(Qt.PointingHandCursor)
        self._btn_trace.clicked.connect(lambda: self._start(list(self._queries)))

        self._btn_stop = QPushButton("  Stop", bar)
        self._btn_stop.setIcon(svg_icon("stop", "#FCA5A5", 13))
        self._btn_stop.setProperty("variant", "danger")
        self._btn_stop.setDisabled(True)
        self._btn_stop.clicked.connect(self._stop)

        self._out_picker = PathDisplayEdit(
            os.path.abspath("boundaries"),
            mode="dir",
            dialog_title="Select Boundary Output Folder",
            parent=bar,
        )

        self._btn_tools = QPushButton("  Sync / GeoTIFF Tools", bar)
        self._btn_tools.setIcon(svg_icon("layers", TEXT_MUTED, 13))
        self._btn_tools.setCheckable(True)
        self._btn_tools.setCursor(Qt.PointingHandCursor)
        self._btn_tools.setToolTip("Open Sync Boundaries and Merge GeoTIFF Satellite Maps tools")
        self._btn_tools.toggled.connect(self._toggle_tools_drawer)

        btn_open_dir = QPushButton("  Open Output Folder", bar)
        btn_open_dir.setIcon(svg_icon("folder", TEXT_MUTED, 13))
        btn_open_dir.setCursor(Qt.PointingHandCursor)
        btn_open_dir.clicked.connect(self._open_output_dir)

        self._eta_badge = EtaBadge(bar)
        b_lay.addWidget(self._btn_trace)
        b_lay.addWidget(self._btn_stop)
        b_lay.addWidget(self._eta_badge)
        b_lay.addSpacing(8)
        b_lay.addWidget(self._out_picker, 1)
        b_lay.addWidget(self._btn_tools)
        b_lay.addWidget(btn_open_dir)
        outer.addWidget(bar)

    def _toggle_tools_drawer(self, checked: bool) -> None:
        self.tools_drawer.setVisible(checked)

    def current_kpis(self) -> list[tuple[str, str, str]]:
        traced = len(self._results_by_name)
        ok = sum(1 for r in self._results_by_name.values() if r.get("status") == "Success")
        fail = traced - ok
        return [
            ("Traced", str(traced), "#F1F5F9"),
            ("Boundaries", str(ok), SUCCESS),
            ("Failed", str(fail), DANGER),
        ]

    def _emit_kpis(self) -> None:
        self.kpis_changed.emit(self.current_kpis())

    def add_queries(self, queries: list[str]) -> int:
        existing = {q.casefold() for q in self._queries}
        new_items: list[str] = []
        for q in queries:
            clean = str(q or "").strip()
            if clean and clean.casefold() not in existing:
                existing.add(clean.casefold())
                self._queries.append(clean)
                new_items.append(clean)
        if new_items:
            self.map.add_queued_names_bulk(new_items)
            self.log_message.emit(f"Imported {len(new_items)} area(s) into Boundary Tracer queue.", "info")
        return len(new_items)

    def _queries_list(self) -> list[str]:
        return list(self._queries)

    _queries_fn = _queries_list

    def _on_js_area_added(self, name: str) -> None:
        clean = name.strip()
        if clean and clean.casefold() not in {q.casefold() for q in self._queries}:
            self._queries.append(clean)

    def _on_js_area_removed(self, name: str) -> None:
        self._queries = [q for q in self._queries if q.casefold() != name.strip().casefold()]

    def _on_js_cleared(self) -> None:
        self._queries.clear()
        self._results_by_name.clear()
        self._emit_kpis()

    def _on_js_trace(self, names: list[str]) -> None:
        if names:
            self._queries = [n.strip() for n in names if n.strip()]
        self._start(list(self._queries))

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Area List", "", "Supported (*.txt *.csv *.xlsx *.xls)"
        )
        if not path:
            return
        try:
            from utils.area_boundary_validator import load_area_records

            recs = load_area_records(path)
            qs = [r.get("query") or r.get("name", "") for r in recs if r.get("query") or r.get("name")]
            n = self.add_queries(qs)
            show_toast(self.window(), f"Imported {n} unique area(s) into map queue", "success")
        except Exception as exc:
            QMessageBox.critical(self, "Load Failed", str(exc))

    def _open_output_dir(self) -> None:
        path = self._out_picker.path() or "boundaries"
        os.makedirs(path, exist_ok=True)
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except Exception:
            webbrowser.open(f"file:///{os.path.abspath(path).replace(os.sep, '/')}")

    def _start(self, queries: list[str]) -> None:
        if not queries:
            show_toast(self.window(), "Add at least one area in the queue card first", "warning")
            return
        if self._running:
            return
        out_dir = self._out_picker.path() or "boundaries"
        os.makedirs(out_dir, exist_ok=True)

        self._running = True
        self._btn_trace.setDisabled(True)
        self._btn_stop.setDisabled(False)
        self.map.set_running_state(True)
        self.map.set_all_statuses(queries, "running")
        self._eta_badge.start(len(queries), "Tracing")
        self.busy_changed.emit(True, f"Tracing 0/{len(queries)}...")
        self.status_changed.emit(f"Tracing {len(queries)} boundary/boundaries...")

        self._thread = QThread(self)
        self._worker = BoundaryTraceWorker(queries, out_dir, headless=bool(self._get_headless()))
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.log_message.connect(self.log_message.emit)
        self._worker.row_ready.connect(self._on_row)
        self._worker.progress.connect(
            lambda d, t: (self._eta_badge.update_progress(d, t, "Tracing"), self.busy_changed.emit(True, f"Tracing {d}/{t}..."))
        )
        self._worker.finished.connect(self._on_finished)
        self._worker.finished.connect(self._thread.quit)
        self._thread.start()

    def _stop(self) -> None:
        if self._worker:
            self._worker.stop()
        self._btn_stop.setDisabled(True)

    def _on_row(self, row: dict[str, Any]) -> None:
        query = str(row.get("query") or "")
        self._results_by_name[query] = row
        ok = row.get("status") == "Success"
        pts_raw = row.get("polygon_points", 0)
        pts = len(pts_raw) if isinstance(pts_raw, (list, tuple)) else int(pts_raw or 0)
        meta = {
            "name": query,
            "display_name": str(row.get("display_name") or query),
            "points": pts,
            "time_s": row.get("elapsed_s", ""),
        }
        self.map.update_area_status(query, "traced" if ok else "failed", meta)

        # Render traced GeoJSON polygon on the Leaflet map
        gj_path = row.get("geojson_path")
        if ok and gj_path and os.path.isfile(str(gj_path)):
            try:
                with open(gj_path, "r", encoding="utf-8") as f:
                    feature = json.load(f)
                self.map.add_boundary_geojson(feature, meta)
            except Exception as exc:
                self.log_message.emit(f"Could not render GeoJSON for {query}: {exc}", "warn")

        self._emit_kpis()

    def _on_finished(self, results: list[dict[str, Any]], stopped: bool) -> None:
        self._running = False
        self._btn_trace.setDisabled(False)
        self._btn_stop.setDisabled(True)
        self.map.set_running_state(False)
        self.busy_changed.emit(False, "")
        self._eta_badge.finish("Stopped" if stopped else "Done")
        ok = sum(1 for r in results if r.get("status") == "Success")
        msg = f"{'Stopped' if stopped else 'Finished'}: {ok}/{len(results)} boundaries traced"
        self.status_changed.emit(msg)
        show_toast(self.window(), msg, "warning" if stopped else "success")

    def _on_export_requested(self, fmt: str, area_name: str) -> None:
        row = self._results_by_name.get(area_name)
        if not row:
            show_toast(self.window(), f"No traced files for {area_name}", "warning")
            return
        key_map = {"geojson": "geojson_path", "kml": "kml_path", "geotiff": "geotiff_path"}
        path = row.get(key_map.get(fmt, ""))
        if path and os.path.exists(str(path)):
            try:
                os.startfile(str(path))  # type: ignore[attr-defined]
            except Exception:
                show_toast(self.window(), f"Saved at: {path}", "info")
        else:
            show_toast(self.window(), f"No {fmt.upper()} file available for {area_name}", "warning")
