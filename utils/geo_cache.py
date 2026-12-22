"""
geo_cache.py
------------
Separate SQLite cache for geocoding lookups (Phase 2, B3).

- Lives in its own database file, geo_cache.db. It never opens jarvis_maps.db.
    installed app : %LOCALAPPDATA%\\JarvisMapsAI\\geo_cache.db
    development   : <project>/cache/geo_cache.db   (git-ignored)
    override      : environment variable JARVIS_GEO_CACHE_FILE (used by tests)
- Stores the provider's raw response so nothing is re-derived or invented later.
- Entries expire after CACHE_TTL_DAYS and are then fetched again.
- Safe for background threads: one connection per thread, WAL journal, busy timeout.
- Deleting the file is always safe; it is rebuilt on demand.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import sys
import threading
import time
from typing import Any, Dict, Optional

CACHE_TTL_DAYS = 180
SCHEMA_VERSION = 1

_local = threading.local()
_init_lock = threading.Lock()
_initialized_paths: set = set()


def cache_path() -> str:
    """Resolves where geo_cache.db lives (never the main application database)."""
    env = os.environ.get("JARVIS_GEO_CACHE_FILE")
    if env:
        return env
    if getattr(sys, "frozen", False):
        base = os.path.join(os.getenv("LOCALAPPDATA", os.path.expanduser("~")), "JarvisMapsAI")
    else:
        base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cache")
    os.makedirs(base, exist_ok=True)
    path = os.path.join(base, "geo_cache.db")
    if os.path.basename(path).lower() == "jarvis_maps.db":   # defensive: never the main DB
        raise RuntimeError("geo_cache must not use the main application database")
    return path


def _connect() -> sqlite3.Connection:
    path = cache_path()
    conns: Dict[str, sqlite3.Connection] = getattr(_local, "conns", None) or {}
    _local.conns = conns
    conn = conns.get(path)
    if conn is None:
        conn = sqlite3.connect(path, timeout=30.0)
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        conns[path] = conn
    with _init_lock:
        if path not in _initialized_paths:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS reverse_geocode (
                        cell_key      TEXT    NOT NULL,
                        provider      TEXT    NOT NULL,
                        zoom          INTEGER NOT NULL,
                        lat           REAL    NOT NULL,
                        lon           REAL    NOT NULL,
                        response_json TEXT    NOT NULL,
                        fetched_at    REAL    NOT NULL,
                        PRIMARY KEY (cell_key, provider, zoom)
                    )
                """)
                conn.execute("CREATE TABLE IF NOT EXISTS cache_meta (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute("INSERT OR IGNORE INTO cache_meta (key, value) VALUES ('schema_version', ?)",
                             (str(SCHEMA_VERSION),))
            _initialized_paths.add(path)
    return conn


def cell_key(lat: float, lon: float, precision: int = 3, step: Optional[float] = None) -> str:
    """
    Grid cell for a coordinate. Default: rounded to 3 decimals (~110 m).
    With step (degrees, e.g. 0.003 ~ 330 m) the cell is a fixed grid square, so every
    point inside it maps to the same key (used for grouped lookups, Phase 3 B4).
    """
    if step:
        return f"s{step:g}:{math.floor(float(lat) / step)}:{math.floor(float(lon) / step)}"
    return f"{round(float(lat), precision):.{precision}f},{round(float(lon), precision):.{precision}f}"


def get_reverse(lat: float, lon: float, provider: str = "nominatim", zoom: int = 14,
                precision: int = 3, max_age_days: float = CACHE_TTL_DAYS,
                step: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Cached raw reverse-geocode response for the cell, or None if missing / expired / unreadable."""
    try:
        row = _connect().execute(
            "SELECT response_json, fetched_at FROM reverse_geocode WHERE cell_key=? AND provider=? AND zoom=?",
            (cell_key(lat, lon, precision, step), provider, zoom),
        ).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    # ">=" so max_age_days=0 always means "expired" (Windows clock ticks can make the age 0.0)
    if time.time() - float(row[1]) >= max_age_days * 86400:
        return None
    try:
        return json.loads(row[0])
    except (ValueError, TypeError):
        return None


def put_reverse(lat: float, lon: float, response: Dict[str, Any], provider: str = "nominatim",
                zoom: int = 14, precision: int = 3, step: Optional[float] = None) -> bool:
    """
    Stores a provider's raw response. lat/lon are the coordinates actually queried.
    Returns False if the cache could not be written.
    """
    try:
        conn = _connect()
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO reverse_geocode (cell_key, provider, zoom, lat, lon, response_json, fetched_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cell_key(lat, lon, precision, step), provider, zoom, float(lat), float(lon),
                 json.dumps(response, ensure_ascii=False), time.time()),
            )
        return True
    except (sqlite3.Error, TypeError, ValueError):
        return False


def stats() -> Dict[str, Any]:
    try:
        conn = _connect()
        n = conn.execute("SELECT COUNT(*) FROM reverse_geocode").fetchone()[0]
        return {"path": cache_path(), "reverse_geocode_entries": n}
    except sqlite3.Error as e:
        return {"path": cache_path(), "error": str(e)}


def close_thread_connections() -> None:
    """Closes this thread's connections (call when a worker thread finishes)."""
    for conn in (getattr(_local, "conns", None) or {}).values():
        try:
            conn.close()
        except sqlite3.Error:
            pass
    _local.conns = {}
