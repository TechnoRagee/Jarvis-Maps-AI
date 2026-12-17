"""
utils/route_distance.py
Road distance & travel duration engine for Jarvis Maps AI.

Supports:
  - Hybrid routing: fast OSRM HTTP API by default, with optional Google Maps
    (Selenium) routing and automatic fallback.
  - Travel modes: Driving, Two-Wheeler, Walking.
  - Flexible inputs: single pairs, multi-line paste, and CSV / Excel files
    (both 4-column lat/lng and 2-column "lat, lng" pair formats).
  - Concurrent batch execution with clean Stop support and column-preserving
    Excel / CSV export.
"""

from __future__ import annotations

import csv
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

import pandas as pd
import requests


OSRM_BASE_URL = "https://router.project-osrm.org/route/v1"

TRAVEL_MODES = ("Driving", "Two-Wheeler", "Walking")
ENGINES = ("OSRM (Fast API)", "Google Maps (Selenium)")


def is_valid_coord(lat: float, lng: float) -> bool:
    """Return True if lat/lng are within valid WGS84 bounds and non-NaN."""
    try:
        lat_f = float(lat)
        lng_f = float(lng)
    except (TypeError, ValueError):
        return False
    if pd.isna(lat_f) or pd.isna(lng_f):
        return False
    return -90.0 <= lat_f <= 90.0 and -180.0 <= lng_f <= 180.0


def parse_coord_pair(text: str) -> tuple[float, float] | None:
    """Parse a single 'lat, lng' or 'lat lng' string into (lat, lng)."""
    if not text or not isinstance(text, str):
        return None
    cleaned = text.strip().replace(";", ",").replace("\t", " ")
    # Extract up to 2 signed floating-point numbers
    nums = re.findall(r"[-+]?\d+(?:\.\d+)?", cleaned)
    if len(nums) != 2:
        return None
    lat, lng = float(nums[0]), float(nums[1])
    if not is_valid_coord(lat, lng):
        return None
    return round(lat, 7), round(lng, 7)


def format_duration(seconds: float | None) -> str:
    """Format duration in seconds into human-readable 'X hr Y mins'."""
    if seconds is None or seconds < 0:
        return "—"
    total_mins = int(round(seconds / 60.0))
    if total_mins < 1:
        return "< 1 min"
    hours, mins = divmod(total_mins, 60)
    if hours == 0:
        return f"{mins} min" if mins == 1 else f"{mins} mins"
    if mins == 0:
        return f"{hours} hr" if hours == 1 else f"{hours} hrs"
    h_unit = "hr" if hours == 1 else "hrs"
    m_unit = "min" if mins == 1 else "mins"
    return f"{hours} {h_unit} {mins} {m_unit}"


def parse_pasted_pairs(text: str) -> list[dict]:
    """
    Parse multi-line pasted coordinate pairs.

    Supported line formats:
      - lat1, lng1, lat2, lng2
      - lat1, lng1 -> lat2, lng2
      - lat1, lng1 | lat2, lng2
      - lat1, lng1 ; lat2, lng2
      - lat1 lng1 lat2 lng2
    """
    rows: list[dict] = []
    if not text:
        return rows

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Skip header line if user pasted from Excel with column names
        if line_no == 1 and any(w in line.lower() for w in ("origin", "lat", "dest", "from", "to")):
            if not re.search(r"[-+]?\d+\.\d+", line):
                continue

        # Try splitting explicit arrow/pipe/semicolon/tab pair separator first
        parts = re.split(r"\s*(?:->|→|\||;|\t)\s*", line)
        if len(parts) == 2:
            p1 = parse_coord_pair(parts[0])
            p2 = parse_coord_pair(parts[1])
            if p1 and p2:
                rows.append({
                    "origin_lat": p1[0],
                    "origin_lng": p1[1],
                    "dest_lat": p2[0],
                    "dest_lng": p2[1],
                    "_raw": {},
                })
                continue

        nums = re.findall(r"[-+]?\d+(?:\.\d+)?", line)
        if len(nums) >= 4:
            o_lat, o_lng = float(nums[0]), float(nums[1])
            d_lat, d_lng = float(nums[2]), float(nums[3])
            if is_valid_coord(o_lat, o_lng) and is_valid_coord(d_lat, d_lng):
                rows.append({
                    "origin_lat": round(o_lat, 7),
                    "origin_lng": round(o_lng, 7),
                    "dest_lat": round(d_lat, 7),
                    "dest_lng": round(d_lng, 7),
                    "_raw": {},
                })
                continue

        rows.append({
            "origin_lat": None,
            "origin_lng": None,
            "dest_lat": None,
            "dest_lng": None,
            "status": f"Invalid Coords (line {line_no})",
            "_raw": {"raw_input": line},
        })

    return rows


def _norm_col(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def _find_col(cols_map: dict[str, str], candidates: tuple[str, ...]) -> str | None:
    for cand in candidates:
        if cand in cols_map:
            return cols_map[cand]
    # Substring fallback
    for cand in candidates:
        for norm_key, orig_col in cols_map.items():
            if cand in norm_key:
                return orig_col
    return None


def load_pairs_from_file(filepath: str) -> tuple[list[dict], list[str]]:
    """
    Load coordinate pairs from a CSV or Excel file.
    Returns (rows, original_columns).
    """
    ext = os.path.splitext(filepath)[1].lower()
    if ext in (".xlsx", ".xls"):
        df = pd.read_excel(filepath)
    else:
        df = pd.read_csv(filepath)

    df = df.dropna(how="all")
    orig_cols = [str(c) for c in df.columns]
    cols_map = {_norm_col(c): str(c) for c in orig_cols}

    o_lat_col = _find_col(cols_map, ("origin_lat", "from_lat", "start_lat", "source_lat", "lat1", "o_lat", "src_lat"))
    o_lng_col = _find_col(cols_map, ("origin_lng", "origin_lon", "origin_long", "from_lng", "from_lon", "start_lng", "start_lon", "source_lng", "lng1", "lon1", "o_lng", "src_lng"))
    d_lat_col = _find_col(cols_map, ("dest_lat", "destination_lat", "to_lat", "end_lat", "target_lat", "lat2", "d_lat"))
    d_lng_col = _find_col(cols_map, ("dest_lng", "dest_lon", "dest_long", "destination_lng", "destination_lon", "to_lng", "to_lon", "end_lng", "end_lon", "target_lng", "lng2", "lon2", "d_lng"))

    o_pair_col = _find_col(cols_map, ("origin", "from", "start", "source", "origin_coords", "from_coords"))
    d_pair_col = _find_col(cols_map, ("destination", "dest", "to", "end", "target", "dest_coords", "to_coords"))

    four_col_ok = all([o_lat_col, o_lng_col, d_lat_col, d_lng_col])
    two_col_ok = all([o_pair_col, d_pair_col])

    if not four_col_ok and not two_col_ok:
        raise ValueError(
            "Could not detect origin/destination coordinate columns.\n"
            "Use either 4 columns (origin_lat, origin_lng, dest_lat, dest_lng) "
            "or 2 pair columns (origin, destination) with 'lat, lng' values."
        )

    rows: list[dict] = []
    for _, rec in df.iterrows():
        raw_dict = {col: ("" if pd.isna(rec[col]) else rec[col]) for col in orig_cols}
        o_lat = o_lng = d_lat = d_lng = None

        if four_col_ok:
            try:
                o_lat = float(rec[o_lat_col])
                o_lng = float(rec[o_lng_col])
                d_lat = float(rec[d_lat_col])
                d_lng = float(rec[d_lng_col])
            except (TypeError, ValueError):
                o_lat = o_lng = d_lat = d_lng = None
        elif two_col_ok:
            p1 = parse_coord_pair(str(rec[o_pair_col]))
            p2 = parse_coord_pair(str(rec[d_pair_col]))
            if p1 and p2:
                o_lat, o_lng = p1
                d_lat, d_lng = p2

        valid = o_lat is not None and is_valid_coord(o_lat, o_lng) and is_valid_coord(d_lat, d_lng)
        rows.append({
            "origin_lat": round(o_lat, 7) if valid else None,
            "origin_lng": round(o_lng, 7) if valid else None,
            "dest_lat": round(d_lat, 7) if valid else None,
            "dest_lng": round(d_lng, 7) if valid else None,
            "status": "Pending" if valid else "Invalid Coords",
            "_raw": raw_dict,
        })

    return rows, orig_cols


def query_osrm(
    o_lat: float,
    o_lng: float,
    d_lat: float,
    d_lng: float,
    travel_mode: str = "Driving",
    timeout: int = 15,
    max_retries: int = 2,
) -> dict:
    """
    Query OSRM public routing API for road distance & duration.
    Note: public router.project-osrm.org reliably serves the 'driving' profile.
    """
    profile = "foot" if travel_mode == "Walking" else "driving"
    url = f"{OSRM_BASE_URL}/{profile}/{o_lng},{o_lat};{d_lng},{d_lat}?overview=false"

    last_err = ""
    for attempt in range(max_retries + 1):
        try:
            resp = requests.get(
                url,
                timeout=timeout,
                headers={"User-Agent": "JarvisMapsAI/1.0"},
            )
            if resp.status_code == 429:
                time.sleep(1.5 * (attempt + 1))
                continue
            data = resp.json()
            code = data.get("code")
            if code == "Ok" and data.get("routes"):
                route = data["routes"][0]
                dist_m = float(route.get("distance", 0.0))
                dur_s = float(route.get("duration", 0.0))
                return {
                    "distance_km": round(dist_m / 1000.0, 2),
                    "duration_mins": round(dur_s / 60.0, 1),
                    "duration_text": format_duration(dur_s),
                    "engine": "OSRM",
                    "status": "OK",
                }
            if code in ("NoRoute", "NoSegment"):
                return {
                    "distance_km": None,
                    "duration_mins": None,
                    "duration_text": "—",
                    "engine": "OSRM",
                    "status": "No Route",
                }
            last_err = data.get("message") or f"HTTP {resp.status_code}"
        except Exception as exc:
            last_err = str(exc)[:80]
            if attempt < max_retries:
                time.sleep(0.8 * (attempt + 1))

    return {
        "distance_km": None,
        "duration_mins": None,
        "duration_text": "—",
        "engine": "OSRM",
        "status": f"Error: {last_err}" if last_err else "Error",
    }


def _parse_gmaps_distance_km(text: str) -> float | None:
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*(km|m|mi)\b", text, re.IGNORECASE)
    if not m:
        return None
    val = float(m.group(1).replace(",", ""))
    unit = m.group(2).lower()
    if unit == "km":
        return round(val, 2)
    if unit == "m":
        return round(val / 1000.0, 2)
    if unit == "mi":
        return round(val * 1.60934, 2)
    return None


def _parse_gmaps_duration_secs(text: str) -> float | None:
    days = re.search(r"(\d+)\s*(?:d|day|days)\b", text, re.IGNORECASE)
    hrs = re.search(r"(\d+)\s*(?:h|hr|hrs|hour|hours)\b", text, re.IGNORECASE)
    mins = re.search(r"(\d+)\s*(?:m|min|mins|minute|minutes)\b", text, re.IGNORECASE)
    if not (days or hrs or mins):
        return None
    total_mins = (
        (int(days.group(1)) * 1440 if days else 0)
        + (int(hrs.group(1)) * 60 if hrs else 0)
        + (int(mins.group(1)) if mins else 0)
    )
    return float(total_mins * 60)


def query_google_maps(
    driver,
    o_lat: float,
    o_lng: float,
    d_lat: float,
    d_lng: float,
    travel_mode: str = "Driving",
    wait_seconds: int = 20,
) -> dict:
    """
    Query Google Maps Directions via an existing Selenium driver.
    """
    from selenium.common.exceptions import TimeoutException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait

    mode_map = {
        "Driving": "driving",
        "Walking": "walking",
        "Two-Wheeler": "two-wheeler",
    }
    gmode = mode_map.get(travel_mode, "driving")
    url = (
        f"https://www.google.com/maps/dir/?api=1"
        f"&origin={o_lat},{o_lng}&destination={d_lat},{d_lng}&travelmode={gmode}"
    )

    try:
        driver.get(url)

        trip_selectors = (
            "div[id^='section-directions-trip-']",
            "div.MespJc",
            "div.XdKEzd",
        )
        WebDriverWait(driver, wait_seconds).until(
            lambda d: any(d.find_elements(By.CSS_SELECTOR, sel) for sel in trip_selectors)
            or "sorry, we could not calculate directions" in d.page_source.lower()
            or "can't find a way there" in d.page_source.lower()
        )

        # If Two-Wheeler URL param wasn't honored, try clicking the motorcycle/two-wheeler tab if visible
        if travel_mode == "Two-Wheeler":
            try:
                btns = driver.find_elements(
                    By.CSS_SELECTOR,
                    "button[aria-label*='Two-wheeler' i], button[data-travel_mode='9'], div[data-travel_mode='9'] button"
                )
                if btns:
                    btns[0].click()
                    time.sleep(1.5)
            except Exception:
                pass

        # Read route trip card text (supports multi-route list & compact single-route card)
        trips = driver.find_elements(
            By.CSS_SELECTOR,
            "div[id^='section-directions-trip-'], div.MespJc, div.XdKEzd"
        )
        for trip in trips:
            txt = (trip.text or "").strip()
            if not txt:
                continue
            dist_km = _parse_gmaps_distance_km(txt)
            dur_s = _parse_gmaps_duration_secs(txt)
            if dist_km is not None and dur_s is not None:
                return {
                    "distance_km": dist_km,
                    "duration_mins": round(dur_s / 60.0, 1),
                    "duration_text": format_duration(dur_s),
                    "engine": "Google Maps",
                    "status": "OK",
                }

        page_lower = driver.page_source.lower()
        if "could not calculate directions" in page_lower or "can't find a way there" in page_lower:
            return {
                "distance_km": None,
                "duration_mins": None,
                "duration_text": "—",
                "engine": "Google Maps",
                "status": "No Route",
            }

        return {
            "distance_km": None,
            "duration_mins": None,
            "duration_text": "—",
            "engine": "Google Maps",
            "status": "Parse Error",
        }
    except TimeoutException:
        return {
            "distance_km": None,
            "duration_mins": None,
            "duration_text": "—",
            "engine": "Google Maps",
            "status": f"Timeout ({wait_seconds}s)",
        }
    except Exception as exc:
        msg = (getattr(exc, "msg", None) or str(exc) or type(exc).__name__).splitlines()[0].strip()
        if not msg or msg == "Message:":
            msg = type(exc).__name__
        return {
            "distance_km": None,
            "duration_mins": None,
            "duration_text": "—",
            "engine": "Google Maps",
            "status": f"Error: {msg[:60]}",
        }


class RouteDistanceRunner:
    """Concurrent batch runner for calculating road distance and travel duration."""

    def __init__(
        self,
        rows: list[dict],
        engine: str = "OSRM (Fast API)",
        travel_mode: str = "Driving",
        fallback_to_gmaps: bool = True,
        workers: int = 4,
        headless: bool = True,
        on_row_done: Callable[[int, dict], None] | None = None,
        on_log: Callable[[str, str], None] | None = None,
        on_complete: Callable[[list[dict]], None] | None = None,
    ):
        self.rows = rows
        self.engine = engine
        self.travel_mode = travel_mode
        self.fallback_to_gmaps = fallback_to_gmaps
        self.workers = max(1, min(workers, 4 if "Google" in engine else 8))
        self.headless = headless
        self.on_row_done = on_row_done
        self.on_log = on_log
        self.on_complete = on_complete

        self.stop_event = threading.Event()
        self._thread_local = threading.local()
        self._drivers_lock = threading.Lock()
        self._drivers: list = []

    def stop(self):
        self.stop_event.set()

    def _log(self, msg: str, tag: str = "normal"):
        if self.on_log:
            self.on_log(msg, tag)

    def _get_driver(self):
        drv = getattr(self._thread_local, "driver", None)
        if drv is None:
            from automation.maps_bot import setup_driver
            drv = setup_driver(headless=self.headless)
            drv.set_page_load_timeout(30)
            self._thread_local.driver = drv
            with self._drivers_lock:
                self._drivers.append(drv)
        return drv

    def _reset_driver(self):
        drv = getattr(self._thread_local, "driver", None)
        if drv is not None:
            with self._drivers_lock:
                if drv in self._drivers:
                    self._drivers.remove(drv)
            try:
                drv.quit()
            except Exception:
                pass
            self._thread_local.driver = None

    def _run_gmaps_with_retry(self, o_lat: float, o_lng: float, d_lat: float, d_lng: float) -> dict:
        for attempt in range(2):
            if self.stop_event.is_set():
                return {
                    "distance_km": None, "duration_mins": None,
                    "duration_text": "—", "engine": "Google Maps", "status": "Stopped",
                }
            drv = self._get_driver()
            res = query_google_maps(drv, o_lat, o_lng, d_lat, d_lng, travel_mode=self.travel_mode)
            if res["status"] in ("OK", "No Route"):
                return res
            if attempt == 0:
                self._reset_driver()
                time.sleep(0.6)
        return res

    def _close_all_drivers(self):
        with self._drivers_lock:
            for drv in self._drivers:
                try:
                    drv.quit()
                except Exception:
                    pass
            self._drivers.clear()

    def _process_one(self, idx: int, row: dict) -> tuple[int, dict]:
        if self.stop_event.is_set():
            return idx, {**row, "status": "Stopped"}

        o_lat = row.get("origin_lat")
        o_lng = row.get("origin_lng")
        d_lat = row.get("dest_lat")
        d_lng = row.get("dest_lng")

        if o_lat is None or d_lat is None or not is_valid_coord(o_lat, o_lng) or not is_valid_coord(d_lat, d_lng):
            return idx, {
                **row,
                "distance_km": None,
                "duration_mins": None,
                "duration_text": "—",
                "travel_mode": self.travel_mode,
                "engine": "—",
                "status": row.get("status") or "Invalid Coords",
            }

        if abs(float(o_lat) - float(d_lat)) < 1e-6 and abs(float(o_lng) - float(d_lng)) < 1e-6:
            return idx, {
                **row,
                "distance_km": 0.0,
                "duration_mins": 0.0,
                "duration_text": "0 mins",
                "travel_mode": self.travel_mode,
                "engine": "Direct",
                "status": "OK",
            }

        use_gmaps = "Google" in self.engine
        # Public OSRM demo only supports reliable driving; use Google Maps for Two-Wheeler if fallback enabled
        if not use_gmaps and self.travel_mode == "Two-Wheeler" and self.fallback_to_gmaps:
            use_gmaps = True

        if not use_gmaps:
            res = query_osrm(o_lat, o_lng, d_lat, d_lng, travel_mode=self.travel_mode)
            if res["status"] != "OK" and self.fallback_to_gmaps and not self.stop_event.is_set():
                self._log(f"   ⚠️ Row {idx + 1}: OSRM ({res['status']}) — falling back to Google Maps...", "warn")
                res = self._run_gmaps_with_retry(o_lat, o_lng, d_lat, d_lng)
        else:
            res = self._run_gmaps_with_retry(o_lat, o_lng, d_lat, d_lng)
            if res["status"] not in ("OK", "No Route", "Stopped") and self.fallback_to_gmaps and self.travel_mode != "Two-Wheeler":
                osrm_res = query_osrm(o_lat, o_lng, d_lat, d_lng, travel_mode=self.travel_mode)
                if osrm_res["status"] == "OK":
                    res = osrm_res

        merged = {
            **row,
            "distance_km": res["distance_km"],
            "duration_mins": res["duration_mins"],
            "duration_text": res["duration_text"],
            "travel_mode": self.travel_mode,
            "engine": res["engine"],
            "status": res["status"],
        }
        return idx, merged

    def run(self):
        results = list(self.rows)
        total = len(self.rows)
        self._log(
            f"🚀 Starting Route Distance batch: {total} pair(s) | Engine: {self.engine} | Mode: {self.travel_mode} | Workers: {self.workers}",
            "info",
        )
        try:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                futures = {
                    pool.submit(self._process_one, idx, row): idx
                    for idx, row in enumerate(self.rows)
                }
                for fut in as_completed(futures):
                    idx, updated = fut.result()
                    results[idx] = updated
                    if self.on_row_done:
                        self.on_row_done(idx, updated)
                    if updated.get("status") == "OK":
                        self._log(
                            f"   ✅ [{idx + 1}/{total}] ({updated['origin_lat']}, {updated['origin_lng']}) → "
                            f"({updated['dest_lat']}, {updated['dest_lng']}) = {updated['distance_km']} km | "
                            f"{updated['duration_text']} [{updated['engine']}]",
                            "success",
                        )
                    elif updated.get("status") != "Stopped":
                        self._log(
                            f"   ⚠️ [{idx + 1}/{total}] {updated.get('status')}",
                            "warn",
                        )
        finally:
            self._close_all_drivers()

        if self.on_complete:
            self.on_complete(results)
        return results


def _build_export_dataframe(rows: list[dict]) -> pd.DataFrame:
    """Build a DataFrame preserving original uploaded columns alongside route outputs."""
    records = []
    for r in rows:
        raw = dict(r.get("_raw") or {})
        out = {
            **raw,
            "Origin Lat": r.get("origin_lat", ""),
            "Origin Lng": r.get("origin_lng", ""),
            "Dest Lat": r.get("dest_lat", ""),
            "Dest Lng": r.get("dest_lng", ""),
            "Distance (km)": r.get("distance_km") if r.get("distance_km") is not None else "",
            "Duration": r.get("duration_text", "—"),
            "Duration (mins)": r.get("duration_mins") if r.get("duration_mins") is not None else "",
            "Travel Mode": r.get("travel_mode", ""),
            "Engine": r.get("engine", ""),
            "Status": r.get("status", ""),
        }
        records.append(out)
    return pd.DataFrame(records)


def export_results_to_excel(rows: list[dict], filepath: str) -> str:
    from utils.export_security import sanitize_dataframe_for_export
    df = sanitize_dataframe_for_export(_build_export_dataframe(rows))
    df.to_excel(filepath, index=False, engine="openpyxl")
    return filepath


def export_results_to_csv(rows: list[dict], filepath: str) -> str:
    from utils.export_security import sanitize_dataframe_for_export
    df = sanitize_dataframe_for_export(_build_export_dataframe(rows))
    df.to_csv(filepath, index=False, encoding="utf-8-sig")
    return filepath


def create_sample_route_csv(filepath: str) -> str:
    sample_rows = [
        {"pair_name": "Nalgonda to Suryapet", "origin_lat": 17.0575, "origin_lng": 79.2684, "dest_lat": 17.1415, "dest_lng": 79.6236},
        {"pair_name": "Suryapet to Khammam", "origin_lat": 17.1415, "origin_lng": 79.6236, "dest_lat": 17.2473, "dest_lng": 80.1514},
        {"pair_name": "Hyderabad to Warangal", "origin_lat": 17.3850, "origin_lng": 78.4867, "dest_lat": 17.9689, "dest_lng": 79.5941},
    ]
    with open(filepath, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["pair_name", "origin_lat", "origin_lng", "dest_lat", "dest_lng"])
        writer.writeheader()
        writer.writerows(sample_rows)
    return filepath
