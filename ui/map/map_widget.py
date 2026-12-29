"""Reusable Leaflet 1.9.4 + QWebChannel map canvas widget (with graceful fallback)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QUrl, Signal, Slot
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

_TEMPLATE_PATH = Path(__file__).with_name("map_template.html")
_USER_AGENT = "JarvisMapsAI/1.2.0 (contact: support@jarvismaps.ai)"


class MapBridge(QObject):
    """JS -> Python QWebChannel bridge contract."""

    map_ready = Signal()
    area_added = Signal(str)
    area_removed = Signal(str)
    trace_requested = Signal(list)
    stop_requested = Signal()
    load_file_requested = Signal()
    queue_cleared = Signal()
    export_requested = Signal(str, str)

    @Slot()
    def onMapReady(self) -> None:
        self.map_ready.emit()

    @Slot(str)
    def onAreaAdded(self, name: str) -> None:
        self.area_added.emit(name)

    @Slot(str)
    def onAreaRemoved(self, name: str) -> None:
        self.area_removed.emit(name)

    @Slot(str)
    def onTraceRequested(self, names_json: str) -> None:
        try:
            names = json.loads(names_json)
            if isinstance(names, list):
                self.trace_requested.emit([str(n) for n in names if str(n).strip()])
        except Exception:
            pass

    @Slot()
    def onStopRequested(self) -> None:
        self.stop_requested.emit()

    @Slot()
    def onLoadFileRequested(self) -> None:
        self.load_file_requested.emit()

    @Slot()
    def onQueueCleared(self) -> None:
        self.queue_cleared.emit()

    @Slot(str, str)
    def onExportRequested(self, fmt: str, area_name: str) -> None:
        self.export_requested.emit(fmt, area_name)


class MapCanvasWidget(QWidget):
    """Full-bleed interactive Leaflet map using QWebEngineView + QWebChannel."""

    def __init__(self, *, show_queue: bool = True, show_results: bool = True, parent=None):
        super().__init__(parent)
        self.bridge = MapBridge(self)
        self._ready = False
        self._pending_js: list[str] = []
        self._view = None
        self._channel = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        try:
            from PySide6.QtCore import QFile, QIODevice
            from PySide6.QtWebChannel import QWebChannel
            from PySide6.QtWebEngineCore import (
                QWebEngineProfile,
                QWebEngineScript,
                QWebEngineSettings,
            )
            from PySide6.QtWebEngineWidgets import QWebEngineView

            profile = QWebEngineProfile.defaultProfile()
            profile.setHttpUserAgent(_USER_AGENT)

            self._view = QWebEngineView(self)
            settings = self._view.settings()
            settings.setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, True)

            # Inject Qt's bundled qwebchannel.js at DocumentCreation so it works
            # reliably regardless of the HTTPS base URL (avoids qrc:// cross-scheme block).
            qwc_file = QFile(":/qtwebchannel/qwebchannel.js")
            qwc_js = ""
            if qwc_file.open(QIODevice.ReadOnly):
                qwc_js = bytes(qwc_file.readAll()).decode("utf-8", errors="ignore")
                qwc_file.close()
            if qwc_js:
                script = QWebEngineScript()
                script.setName("qwebchannel")
                script.setSourceCode(qwc_js)
                script.setInjectionPoint(QWebEngineScript.DocumentCreation)
                script.setWorldId(QWebEngineScript.MainWorld)
                script.setRunsOnSubFrames(False)
                self._view.page().scripts().insert(script)

            self._channel = QWebChannel(self._view.page())
            self._channel.registerObject("mapBridge", self.bridge)
            self._view.page().setWebChannel(self._channel)

            self.bridge.map_ready.connect(self._on_map_ready)

            html_src = _TEMPLATE_PATH.read_text(encoding="utf-8")
            carto_key = os.getenv("CARTO_API_KEY", "").strip()
            html_src = (
                html_src.replace("__CARTO_API_KEY__", carto_key)
                .replace("__SHOW_QUEUE__", "true" if show_queue else "false")
                .replace("__SHOW_RESULTS__", "true" if show_results else "false")
            )
            self._view.setHtml(html_src, QUrl("https://jarvismaps.local/"))
            lay.addWidget(self._view)
        except Exception as exc:
            fallback = QLabel(
                f"Interactive map requires PySide6-WebEngine.\n({exc})\n\n"
                "All tables, queues, and exports remain fully functional.",
                self,
            )
            fallback.setAlignment(Qt.AlignCenter)
            fallback.setWordWrap(True)
            fallback.setStyleSheet(
                "background:#0B0F17; color:#94A3B8; border:1px solid #243044; "
                "border-radius:10px; padding:24px; font-size:12px;"
            )
            lay.addWidget(fallback)

    def has_webengine(self) -> bool:
        return self._view is not None

    def _on_map_ready(self) -> None:
        self._ready = True
        for script in self._pending_js:
            self._view.page().runJavaScript(script)
        self._pending_js.clear()

    def _run_js(self, script: str) -> None:
        if self._view is None:
            return
        if not self._ready:
            self._pending_js.append(script)
            return
        self._view.page().runJavaScript(script)

    def add_queued_name(self, name: str) -> None:
        self._run_js(f"window.addQueuedName({json.dumps(name)});")

    def add_queued_names_bulk(self, names: list[str]) -> None:
        if names:
            self._run_js(f"window.addQueuedNamesBulk({json.dumps(list(names))});")

    def set_all_statuses(self, names: list[str], status: str) -> None:
        if names:
            self._run_js(f"window.setAllStatuses({json.dumps(list(names))}, {json.dumps(status)});")

    def update_area_status(self, name: str, status: str, meta: dict[str, Any] | None = None) -> None:
        self._run_js(
            f"window.updateAreaStatus({json.dumps(name)}, {json.dumps(status)}, {json.dumps(meta or {})});"
        )

    def set_running_state(self, running: bool) -> None:
        self._run_js(f"window.setRunningState({'true' if running else 'false'});")

    def add_boundary_geojson(self, feature: dict[str, Any], meta: dict[str, Any] | None = None) -> None:
        self._run_js(
            f"window.addBoundaryGeoJSON({json.dumps(feature)}, {json.dumps(meta or {})});"
        )

    def add_route_polyline(self, coords: list[list[float]], label: str = "", color: str = "#0EA5E9") -> None:
        self._run_js(
            f"window.addRoutePolyline({json.dumps(coords)}, {json.dumps(label)}, {json.dumps(color)});"
        )

    def add_marker(self, lat: float, lng: float, label: str = "", color: str = "#0EA5E9") -> None:
        self._run_js(
            f"window.addMarker({float(lat)}, {float(lng)}, {json.dumps(label)}, {json.dumps(color)});"
        )

    def clear_overlays(self) -> None:
        self._run_js("window.clearOverlays();")

    def clear_all(self) -> None:
        self._run_js("window.clearAll();")

    def fit_all(self) -> None:
        self._run_js("window.fitAllBoundaries();")

    def focus_boundary(self, name: str) -> None:
        self._run_js(f"window.focusBoundary({json.dumps(name)});")

    def set_layer(self, layer_name: str) -> None:
        self._run_js(f"window.setLayer({json.dumps(layer_name)});")
