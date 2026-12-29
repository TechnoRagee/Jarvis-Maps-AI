"""Unified GIS Studio main window shell."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ui.tabs.amenity_finder_tab import AmenityFinderTab
from ui.tabs.area_explorer_tab import AreaExplorerTab
from ui.tabs.boundary_tracer_tab import BoundaryTracerTab
from ui.tabs.boundary_validator_tab import BoundaryValidatorTab
from ui.tabs.bulk_runner_tab import BulkRunnerTab
from ui.tabs.coordinates_tab import CoordinatesTab
from ui.tabs.history_tab import HistoryTab
from ui.tabs.route_distance_tab import RouteDistanceTab
from ui.theme import enable_windows_dark_titlebar, get_app_version
from ui.widgets.header_bar import HeaderBar
from ui.widgets.log_drawer import LogDrawer
from ui.widgets.sidebar import SidebarWidget
from ui.widgets.toast import show_toast


_PAGE_META: dict[str, tuple[str, str]] = {
    "coordinates": ("Coordinates Extractor", "Batch geocode places and extract verified latitude/longitude coordinates"),
    "boundary": ("Boundary Tracer", "Trace official Google Maps polygon boundaries on an interactive map"),
    "amenity": ("Amenity Finder", "Discover categorized POIs with Table / Split / Map views"),
    "area_explorer": ("Area Explorer", "Discover localities, societies, sectors, and boundaries across India"),
    "bulk": ("Bulk Runner", "Run multi-job CSV extraction queues with per-job progress"),
    "validator": ("Boundary Validator", "Validate red perimeter outlines with live mini polygon preview"),
    "route_distance": ("Route Distance", "Compute road distances and durations on a 65/35 map split"),
    "history": ("History", "Search and browse persisted records in jarvis_maps.db"),
}


class MainWindow(QMainWindow):
    """Unified GIS Studio shell: rail + header KPIs + stack + docked bottom log drawer."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Jarvis Maps AI v{get_app_version()} — GIS Studio")
        self.setMinimumSize(960, 600)
        self._fit_to_screen()
        self._auto_collapsed_once = False

        central = QWidget(self)
        self.setCentralWidget(central)
        shell = QHBoxLayout(central)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        self._sidebar = SidebarWidget(initial_key="boundary", parent=central)
        self._sidebar.tab_selected.connect(self._switch_tab)
        shell.addWidget(self._sidebar)

        right = QWidget(central)
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(0)

        self._header = HeaderBar(right)
        self._header.headless_changed.connect(self._on_global_headless_changed)
        right_lay.addWidget(self._header)

        self._stack = QStackedWidget(right)
        # Single docked collapsible bottom log drawer (30px collapsed)
        self._log_drawer = LogDrawer("Studio Log", right)
        self._tabs: dict[str, QWidget] = {}
        self._build_tabs()
        right_lay.addWidget(self._stack, 1)
        right_lay.addWidget(self._log_drawer)

        shell.addWidget(right, 1)
        self._active_key = "boundary"
        self._switch_tab("boundary")

    def _fit_to_screen(self) -> None:
        from PySide6.QtWidgets import QApplication

        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            self.resize(1280, 720)
            return
        avail = screen.availableGeometry()
        target_w = max(960, min(1440, int(avail.width() * 0.92)))
        target_h = max(600, min(900, int(avail.height() * 0.92)))
        self.resize(target_w, target_h)
        x = avail.x() + (avail.width() - target_w) // 2
        y = avail.y() + (avail.height() - target_h) // 2
        self.move(x, y)

    def _apply_responsive_sidebar(self, width: int) -> None:
        if width < 1240 and self._sidebar.is_expanded and not self._auto_collapsed_once:
            self._auto_collapsed_once = True
            self._sidebar.toggle()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        enable_windows_dark_titlebar(self)
        self._apply_responsive_sidebar(self.width())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_responsive_sidebar(event.size().width())

    def _is_headless(self) -> bool:
        return self._header.is_headless()

    def _on_global_headless_changed(self, checked: bool) -> None:
        self._log_drawer.append_log(
            f"Global Headless Mode set to {'ON' if checked else 'OFF'}.", "info"
        )
        # Sync existing per-tab checkboxes where present
        for tab in self._tabs.values():
            cb = getattr(tab, "_headless_cb", None)
            if cb is not None:
                cb.blockSignals(True)
                cb.setChecked(checked)
                cb.blockSignals(False)

    def _build_tabs(self) -> None:
        self.coordinates_tab = CoordinatesTab(self._stack)
        self.boundary_tab = BoundaryTracerTab(get_headless=self._is_headless, parent=self._stack)
        self.amenity_tab = AmenityFinderTab(self._stack)
        self.area_tab = AreaExplorerTab(self._stack)
        self.bulk_tab = BulkRunnerTab(self._stack)
        self.validator_tab = BoundaryValidatorTab(
            get_active_areas=lambda: list(self.area_tab._results),
            parent=self._stack,
        )
        self.route_distance_tab = RouteDistanceTab(self._stack)
        self.history_tab = HistoryTab(self._stack)

        self._tabs = {
            "coordinates": self.coordinates_tab,
            "boundary": self.boundary_tab,
            "amenity": self.amenity_tab,
            "area_explorer": self.area_tab,
            "bulk": self.bulk_tab,
            "validator": self.validator_tab,
            "route_distance": self.route_distance_tab,
            "history": self.history_tab,
        }

        for key, widget in self._tabs.items():
            if hasattr(widget, "status_changed"):
                widget.status_changed.connect(lambda msg, k=key: self._on_status(k, msg))
            if hasattr(widget, "busy_changed"):
                widget.busy_changed.connect(self._header.set_busy)
            if hasattr(widget, "log_message"):
                widget.log_message.connect(self._log_drawer.append_log)
            if hasattr(widget, "kpis_changed"):
                widget.kpis_changed.connect(lambda items, k=key: self._on_kpis(k, items))
            self._stack.addWidget(widget)

        self.area_tab.send_to_tracer.connect(self._on_send_to_tracer)
        self.validator_tab.send_to_tracer.connect(self._on_send_to_tracer)

    def _on_status(self, _key: str, text: str) -> None:
        self._log_drawer.append_log(text, "info")

    def _on_kpis(self, key: str, items: list[tuple[str, str, str]]) -> None:
        if key == self._active_key:
            self._header.set_kpis(items)

    def _switch_tab(self, key: str) -> None:
        widget = self._tabs.get(key)
        if not widget:
            return
        self._active_key = key
        self._stack.setCurrentWidget(widget)
        self._sidebar.set_active(key)
        title, subtitle = _PAGE_META.get(key, (key, ""))
        self._header.set_page(title, subtitle)
        if key == "history" and hasattr(widget, "refresh"):
            widget.refresh()
        if hasattr(widget, "current_kpis"):
            self._header.set_kpis(widget.current_kpis())
        else:
            self._header.set_kpis([])

    def _on_send_to_tracer(self, rows: list[dict]) -> None:
        from utils.area_boundary_validator import build_boundary_query

        queries = []
        for item in rows:
            q = item.get("query") or build_boundary_query(
                item.get("name", ""),
                item.get("parent_area", ""),
            )
            if q:
                queries.append(q)
        added = self.boundary_tab.add_queries(queries)
        self._switch_tab("boundary")
        show_toast(self, f"Imported {added} area(s) into Boundary Tracer map queue", "success")
