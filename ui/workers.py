"""Background QThread workers emitting Qt signals to the UI thread."""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import QObject, Signal


class LicenseVerifyWorker(QObject):
    """Runs verify_online_license() off the GUI thread (handles 35s Render cold starts)."""

    completed = Signal(dict)
    failed = Signal(str)

    def __init__(self, key_or_password: str):
        super().__init__()
        self._key = key_or_password

    def run(self) -> None:
        try:
            from utils.license_manager import verify_online_license

            result = verify_online_license(self._key)
            self.completed.emit(result if isinstance(result, dict) else {"status": "error", "message": str(result)})
        except Exception as exc:
            self.failed.emit(str(exc))


class AreaSearchWorker(QObject):
    """Runs utils.area_explorer.fetch_areas() on a QThread with cooperative stop."""

    log_message = Signal(str, str)
    results_ready = Signal(list, str, list)
    error = Signal(str)
    finished = Signal(bool, int)

    def __init__(
        self,
        *,
        city: str,
        area_types: list[str],
        limit: int | None,
        source: str,
        headless: bool,
        state_code: str,
        strict_boundary: bool,
        location_type: str,
        include_pin_lookups: bool,
        resume: bool = True,
        always_supplement_gmaps: bool = False,
        district_sweep: bool = False,
    ):
        super().__init__()
        self._city = city
        self._area_types = list(area_types)
        self._limit = limit
        self._source = source
        self._headless = headless
        self._state_code = state_code
        self._strict_boundary = strict_boundary
        self._location_type = location_type
        self._include_pin = include_pin_lookups
        self._resume = resume
        self._always_gmaps = always_supplement_gmaps
        self._district_sweep = district_sweep
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        results: list[dict[str, Any]] = []
        try:
            from utils.area_explorer import fetch_areas

            results = (
                fetch_areas(
                    city=self._city,
                    area_type=self._area_types,
                    limit=self._limit,
                    log_callback=lambda msg, tag="info": self.log_message.emit(str(msg), str(tag)),
                    source=self._source,
                    headless=self._headless,
                    state_code=self._state_code,
                    strict_boundary=self._strict_boundary,
                    location_type=self._location_type,
                    stop_check=self._stop_event.is_set,
                    resume=self._resume,
                    background_enrichment=True,
                    include_pin_lookups=self._include_pin,
                    always_supplement_gmaps=self._always_gmaps,
                    district_sweep=self._district_sweep,
                )
                or []
            )
            self.results_ready.emit(results, self._city, self._area_types)
        except Exception as exc:
            self.error.emit(str(exc))
        finally:
            self.finished.emit(self._stop_event.is_set(), len(results))


class EnrichmentBridge(QObject):
    """Bridges utils.area_enrichment.EnrichmentWorker callbacks into thread-safe Qt signals."""

    updates_ready = Signal(dict)
    progress = Signal(int, int)
    done = Signal(dict)

    def __init__(self, records: list[dict[str, Any]], *, include_pin: bool = False):
        super().__init__()
        from utils.area_enrichment import EnrichmentWorker

        self._worker = EnrichmentWorker(
            records,
            on_updates=lambda u: self.updates_ready.emit(u),
            on_progress=lambda d, t: self.progress.emit(d, t),
            on_done=lambda s: self.done.emit(s),
            include_pin=include_pin,
        )

    @property
    def total_rows(self) -> int:
        return self._worker.total_rows

    @property
    def is_alive(self) -> bool:
        return self._worker.is_alive()

    @property
    def stopping(self) -> bool:
        return self._worker.stopping

    def start(self) -> None:
        self._worker.start()

    def stop(self) -> None:
        self._worker.stop()


class CoordinatesWorker(QObject):
    """Batch geocodes queries via automation.maps_bot on a background QThread."""

    log_message = Signal(str, str)
    row_ready = Signal(dict)
    progress = Signal(int, int)
    finished = Signal(list, bool)

    def __init__(self, queries: list[str], *, headless: bool = True):
        super().__init__()
        self._queries = [q.strip() for q in queries if q and q.strip()]
        self._headless = headless
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        results: list[dict[str, Any]] = []
        driver = None
        total = len(self._queries)
        try:
            from automation.maps_bot import search_location, setup_driver

            driver = setup_driver(headless=self._headless, lightweight=False)
            for idx, query in enumerate(self._queries, start=1):
                if self._stop_event.is_set():
                    self.log_message.emit("Stopped by user.", "warn")
                    break
                self.log_message.emit(f"[{idx}/{total}] Searching: {query}", "info")
                try:
                    res = search_location(driver, query)
                except Exception as exc:
                    res = {"query": query, "place": query, "status": "Failed", "error": str(exc)}
                if not isinstance(res, dict):
                    res = {"query": query, "place": query, "status": "Failed", "error": "No result returned"}
                res.setdefault("place", query)
                res.setdefault("query", query)
                results.append(res)
                self.row_ready.emit(res)
                if res.get("status") == "Success":
                    self.log_message.emit(f"  ✓ {res.get('latitude')}, {res.get('longitude')} — {res.get('address', '')}", "success")
                else:
                    self.log_message.emit(f"  ✕ {res.get('error', 'Coordinates not found')}", "error")
                self.progress.emit(idx, total)
        except Exception as exc:
            self.log_message.emit(f"Coordinates worker error: {exc}", "error")
        finally:
            if driver is not None:
                try:
                    driver.quit()
                except Exception:
                    pass
            if results:
                try:
                    from utils.db_handler import save_coordinate_results

                    saved = save_coordinate_results(results)
                    self.log_message.emit(f"Saved {saved} coordinate result(s) to History.", "success")
                except Exception as exc:
                    self.log_message.emit(f"Could not save coordinates to History: {exc}", "warn")
            self.finished.emit(results, self._stop_event.is_set())


class BoundaryTraceWorker(QObject):
    """Extracts official Google Maps polygon boundaries sequentially on a QThread."""

    log_message = Signal(str, str)
    row_ready = Signal(dict)
    progress = Signal(int, int)
    finished = Signal(list, bool)

    def __init__(self, queries: list[str], output_dir: str, *, headless: bool = True):
        super().__init__()
        self._queries = [q.strip() for q in queries if q and q.strip()]
        self._output_dir = output_dir or "boundaries"
        self._headless = headless
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        import time
        from utils.boundary_extractor import export_boundary

        try:
            import playwright_pipeline

            playwright_pipeline.BOUNDARY_HEADLESS = self._headless
        except Exception:
            pass

        results: list[dict[str, Any]] = []
        total = len(self._queries)
        for idx, query in enumerate(self._queries, start=1):
            if self._stop_event.is_set():
                self.log_message.emit("Boundary tracing stopped by user.", "warn")
                break
            t0 = time.time()
            self.log_message.emit(f"[{idx}/{total}] Tracing boundary: {query}", "info")
            try:
                res = export_boundary(query, self._output_dir)
            except Exception as exc:
                res = {"query": query, "status": "Failed", "error": str(exc)}
            if not isinstance(res, dict):
                res = {"query": query, "status": "Failed", "error": "No result returned"}
            elapsed = time.time() - t0
            res.setdefault("query", query)
            res["elapsed_s"] = round(elapsed, 1)
            results.append(res)
            try:
                from utils.db_handler import save_boundary_result

                save_boundary_result(res)
            except Exception as exc:
                self.log_message.emit(f"  ⚠ Could not save boundary to History: {exc}", "warn")
            self.row_ready.emit(res)
            if res.get("status") == "Success":
                self.log_message.emit(
                    f"  ✓ {res.get('display_name', query)} ({elapsed:.1f}s)", "success"
                )
            else:
                self.log_message.emit(
                    f"  ✕ {res.get('error', 'No boundary found')} ({elapsed:.1f}s)", "error"
                )
            self.progress.emit(idx, total)

        self.finished.emit(results, self._stop_event.is_set())


class AmenitySearchWorker(QObject):
    """Searches categorized amenities via utils.amenity_finder.fetch_amenities on a QThread."""

    log_message = Signal(str, str)
    results_ready = Signal(list, list, str)
    progress = Signal(int, int)
    finished = Signal(bool, int)

    def __init__(
        self,
        *,
        amenities: list[str],
        area: str,
        level: str,
        limit: int,
        headless: bool = True,
    ):
        super().__init__()
        self._amenities = list(amenities)
        self._area = area.strip()
        self._level = level
        self._limit = limit
        self._headless = headless
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        from utils.amenity_finder import _is_valid_place_name, fetch_amenities

        all_results: list[dict[str, Any]] = []
        search_area = self._area
        search_dist = None
        if "," in self._area:
            parts = [p.strip() for p in self._area.split(",") if p.strip()]
            if len(parts) >= 2:
                search_area, search_dist = parts[0], parts[1]

        total = len(self._amenities)
        for idx, amenity in enumerate(self._amenities, start=1):
            if self._stop_event.is_set():
                self.log_message.emit("Amenity search stopped by user.", "warn")
                break
            self.log_message.emit(f"[{idx}/{total}] Searching '{amenity}' in {self._area}...", "info")
            try:
                rows = (
                    fetch_amenities(
                        amenity,
                        search_area,
                        self._level,
                        self._limit,
                        district=search_dist,
                        log_callback=lambda m, tag="info": self.log_message.emit(str(m), str(tag)),
                        headless=self._headless,
                    )
                    or []
                )
                for r in rows:
                    r.setdefault("amenity", amenity)
                    r["area"] = self._area
                all_results.extend(rows)
            except Exception as exc:
                self.log_message.emit(f"  ⚠ {amenity}: {exc}", "error")
            self.progress.emit(idx, total)

        # Deduplicate overlapping searches & filter invalid place names
        unique: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        for r in all_results:
            name = str(r.get("name", "")).strip()
            lat = str(r.get("latitude", "")).strip()
            lng = str(r.get("longitude", "")).strip()
            if not name or not _is_valid_place_name(name):
                continue
            if not lat or not lng or lat.lower() in ("n/a", "none") or lng.lower() in ("n/a", "none"):
                continue
            key = (name.lower(), lat, lng)
            if key not in seen:
                seen.add(key)
                unique.append(r)

        results = unique[: self._limit] if self._limit > 0 else unique
        if results:
            try:
                from utils.db_handler import save_amenity_results

                saved = save_amenity_results(results)
                self.log_message.emit(f"Saved {saved} amenities to database.", "success")
            except Exception as exc:
                self.log_message.emit(f"DB save note: {exc}", "warn")

        self.results_ready.emit(results, self._amenities, self._area)
        self.finished.emit(self._stop_event.is_set(), len(results))

