"""
pin_directory.py
----------------
Separate data store for the official All India PIN Code Directory (Phase 4, Stage 1).

What it is
- Its own SQLite file, pin_directory.db. It never opens jarvis_maps.db. The file is created
  only by an import; lookups and checks never create it.
    installed app : %LOCALAPPDATA%\\JarvisMapsAI\\pin_directory.db
    development   : <project>/cache/pin_directory.db   (git-ignored)
    override      : environment variable JARVIS_PIN_DIRECTORY_FILE (used by tests)
- Every import is a separate, immutable "run". Original records are stored verbatim
  (raw JSON of each source row) next to the parsed fields, so nothing is lost or rewritten.
- Provenance per run: source URL, source name, download date, import time, file name,
  SHA-256 of the file, row count, licence name / reference and whether the licence was
  verified, plus the exact validation rules (thresholds) used.
- Only an official data.gov.in source can become the ACTIVE production run, and only after
  the licence has been verified. Anything else is stored as a TEST run that is never used.

What it does NOT do (Phase 4 decisions)
- It never assigns a PIN to a place from the nearest post office.
- Postal district labels are kept as "postal_district" and are never used as
  administrative districts.
- Post-office coordinates are points, never PIN delivery boundaries.
- It never corrects coordinates. Swapped / invalid values are flagged, not fixed.

Coordinate validation (one status per office, all flags kept for audit)
  VALID           numeric, inside the India bounding box, not suspiciously shared
  MISSING         blank / "NA" / not provided
  INVALID         not a number, or outside -90..90 / -180..180
  PLACEHOLDER     0 or 1 values (0/0, 1/1, any 0)
  SWAPPED         outside India as given, but inside India if latitude and longitude are
                  exchanged (flagged only; never auto-corrected)
  OUTSIDE_INDIA   plausible numbers outside the India bounding box
  SUSPECT_SHARED  valid point shared exactly by >= SHARED_POINT_THRESHOLD offices (a
                  district / division approximation, not a real office location)
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
from collections import Counter
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

SCHEMA_VERSION = 1

# Validation rules (recorded with every run so results stay auditable)
INDIA_BBOX = {"lat_min": 6.0, "lat_max": 37.6, "lon_min": 68.0, "lon_max": 97.5}
SHARED_POINT_THRESHOLD = 20
OFFICIAL_HOSTS = ("data.gov.in",)          # production runs must come from here

STATUS_VALID, STATUS_MISSING, STATUS_INVALID = "VALID", "MISSING", "INVALID"
STATUS_PLACEHOLDER, STATUS_SWAPPED, STATUS_OUTSIDE = "PLACEHOLDER", "SWAPPED", "OUTSIDE_INDIA"
STATUS_SHARED = "SUSPECT_SHARED"

# data.gov.in CSV headers and API (JSON) keys -> our field names
_FIELD_ALIASES = {
    "circlename": "circle", "regionname": "region", "divisionname": "division",
    "officename": "office_name", "pincode": "pincode", "officetype": "office_type",
    "delivery": "delivery", "district": "postal_district", "statename": "state",
    "latitude": "latitude", "longitude": "longitude",
}
REQUIRED_FIELDS = ("pincode", "office_name", "latitude", "longitude")

_local = threading.local()


class PinDirectoryError(Exception):
    pass


# ─────────────────────────────────────────────────────────────
#  STORAGE
# ─────────────────────────────────────────────────────────────

def store_path() -> str:
    env = os.environ.get("JARVIS_PIN_DIRECTORY_FILE")
    if env:
        path = env
    else:
        if getattr(sys, "frozen", False):
            base = os.path.join(os.getenv("LOCALAPPDATA", os.path.expanduser("~")), "JarvisMapsAI")
        else:
            base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cache")
        os.makedirs(base, exist_ok=True)
        path = os.path.join(base, "pin_directory.db")
    if os.path.basename(path).lower() == "jarvis_maps.db":
        raise PinDirectoryError("The PIN directory must not use the main application database.")
    return path


def store_exists() -> bool:
    """True once something has been imported. Read-only checks never create the store."""
    try:
        return os.path.isfile(store_path())
    except PinDirectoryError:
        return False


def _connect() -> sqlite3.Connection:
    path = store_path()
    conns = getattr(_local, "conns", None) or {}
    _local.conns = conns
    conn = conns.get(path)
    if conn is None:
        conn = sqlite3.connect(path, timeout=30.0)
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        _init_schema(conn)
        conns[path] = conn
    return conn


def _init_schema(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS import_runs (
                run_id            INTEGER PRIMARY KEY AUTOINCREMENT,
                source_name       TEXT NOT NULL,
                source_url        TEXT NOT NULL,
                is_official       INTEGER NOT NULL,
                downloaded_at     TEXT NOT NULL,
                imported_at       TEXT NOT NULL,
                file_name         TEXT NOT NULL,
                file_sha256       TEXT NOT NULL,
                row_count         INTEGER NOT NULL,
                licence_name      TEXT NOT NULL,
                licence_reference TEXT NOT NULL,
                licence_verified  INTEGER NOT NULL,
                rules_json        TEXT NOT NULL,
                summary_json      TEXT NOT NULL,
                status            TEXT NOT NULL      -- IMPORTED / ACTIVE / SUPERSEDED / TEST
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS offices_raw (
                run_id   INTEGER NOT NULL REFERENCES import_runs(run_id),
                row_no   INTEGER NOT NULL,
                raw_json TEXT NOT NULL,              -- the source row exactly as read
                PRIMARY KEY (run_id, row_no)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS offices (
                run_id          INTEGER NOT NULL REFERENCES import_runs(run_id),
                row_no          INTEGER NOT NULL,
                pincode         TEXT NOT NULL,
                office_name     TEXT,
                office_type     TEXT,
                delivery        TEXT,
                circle          TEXT,
                region          TEXT,
                division        TEXT,
                postal_district TEXT,                -- postal label; NOT an administrative district
                state           TEXT,
                latitude_raw    TEXT,
                longitude_raw   TEXT,
                latitude        REAL,                -- set only when the value parses as a number
                longitude       REAL,
                coord_status    TEXT NOT NULL,
                coord_flags     TEXT NOT NULL,       -- JSON list of every rule that fired
                PRIMARY KEY (run_id, row_no)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_offices_pin ON offices (run_id, pincode)")
        conn.execute("CREATE TABLE IF NOT EXISTS store_meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR IGNORE INTO store_meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))


def close_thread_connections() -> None:
    for conn in (getattr(_local, "conns", None) or {}).values():
        try:
            conn.close()
        except sqlite3.Error:
            pass
    _local.conns = {}


# ─────────────────────────────────────────────────────────────
#  VALIDATION
# ─────────────────────────────────────────────────────────────

def _parse_float(v: Any) -> Optional[float]:
    s = str(v if v is not None else "").strip()
    if s == "" or s.upper() in ("NA", "N/A", "NULL", "NONE", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return float("nan")


def _in_india(lat: float, lon: float) -> bool:
    b = INDIA_BBOX
    return b["lat_min"] <= lat <= b["lat_max"] and b["lon_min"] <= lon <= b["lon_max"]


def classify_coordinates(lat_raw: Any, lon_raw: Any) -> Tuple[str, List[str], Optional[float], Optional[float]]:
    """
    Returns (status, flags, lat, lon) for one office. lat/lon are the parsed numbers as given
    (never swapped or corrected). SUSPECT_SHARED is decided later across the whole run.
    """
    lat, lon = _parse_float(lat_raw), _parse_float(lon_raw)
    if lat is None or lon is None:
        return STATUS_MISSING, ["missing_value"], None, None
    if lat != lat or lon != lon:                                   # NaN -> not a number
        return STATUS_INVALID, ["not_a_number"], None, None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return STATUS_INVALID, ["out_of_range"], lat, lon
    if lat in (0.0, 1.0) or lon in (0.0, 1.0):
        return STATUS_PLACEHOLDER, ["placeholder_0_or_1"], lat, lon
    if not _in_india(lat, lon):
        if _in_india(lon, lat):
            return STATUS_SWAPPED, ["lat_lon_swapped_candidate"], lat, lon
        return STATUS_OUTSIDE, ["outside_india_bbox"], lat, lon
    return STATUS_VALID, [], lat, lon


def _normalize_row(raw: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in raw.items():
        key = str(k or "").strip().lower().replace(" ", "").replace("_", "")
        field = _FIELD_ALIASES.get(key)
        if field:
            out[field] = "" if v is None else str(v).strip()
    return out


# ─────────────────────────────────────────────────────────────
#  IMPORT
# ─────────────────────────────────────────────────────────────

def _is_official(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in OFFICIAL_HOSTS)


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_rows(path: str) -> Iterable[Dict[str, Any]]:
    """Reads a data.gov.in CSV, or a JSON export / API response ({"records": [...]} or a list)."""
    if path.lower().endswith(".json"):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        records = data.get("records", data) if isinstance(data, dict) else data
        if not isinstance(records, list):
            raise PinDirectoryError("JSON file has no list of records.")
        yield from records
        return
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def import_directory(path: str, *, source_url: str, downloaded_at: str,
                     source_name: str = "All India Pincode Directory (Department of Posts, data.gov.in)",
                     licence_name: str = "Government Open Data License - India (GODL-India)",
                     licence_reference: str = "",
                     licence_verified: bool = False,
                     allow_unofficial_for_testing: bool = False) -> Dict[str, Any]:
    """
    Imports one directory file as a new run (existing runs are never changed).

    - source_url must be a data.gov.in URL for a production run. Any other source is refused
      unless allow_unofficial_for_testing=True, in which case the run is stored as TEST and
      can never be activated.
    - downloaded_at: when the file was downloaded from the source (ISO date/time).
    Returns the run summary (run_id, status, counts per coordinate status, ...).
    """
    if not os.path.isfile(path):
        raise PinDirectoryError(f"File not found: {path}")
    official = _is_official(source_url)
    if not official and not allow_unofficial_for_testing:
        raise PinDirectoryError(
            f"Refused: '{source_url}' is not an official data.gov.in source. Third-party copies "
            "cannot be used as production data.")
    if not str(downloaded_at or "").strip():
        raise PinDirectoryError("downloaded_at is required (when the file was downloaded).")

    rows = list(_read_rows(path))
    if not rows:
        raise PinDirectoryError("The file contains no records.")
    norm = [_normalize_row(r) for r in rows]
    missing_cols = [f for f in REQUIRED_FIELDS if f not in norm[0]]
    if missing_cols:
        raise PinDirectoryError(f"Required columns not found: {missing_cols}")

    classified = []
    for n in norm:
        status, flags, lat, lon = classify_coordinates(n.get("latitude"), n.get("longitude"))
        classified.append([status, flags, lat, lon])
    # Suspiciously shared points: same exact raw pair on >= threshold otherwise-valid offices
    point_use = Counter((n.get("latitude"), n.get("longitude"))
                        for n, c in zip(norm, classified) if c[0] == STATUS_VALID)
    for n, c in zip(norm, classified):
        if c[0] == STATUS_VALID:
            k = point_use[(n.get("latitude"), n.get("longitude"))]
            if k >= SHARED_POINT_THRESHOLD:
                c[0] = STATUS_SHARED
                c[1] = c[1] + [f"shared_by_{k}_offices"]

    counts = Counter(c[0] for c in classified)
    pins = {n.get("pincode", "") for n in norm if n.get("pincode")}
    pins_valid = {n.get("pincode") for n, c in zip(norm, classified) if c[0] == STATUS_VALID}
    summary = {
        "rows": len(rows),
        "pincodes": len(pins),
        "pincodes_with_valid_point": len(pins_valid),
        "coord_status_counts": dict(sorted(counts.items())),
        "rows_without_pincode": sum(1 for n in norm if not n.get("pincode")),
    }
    rules = {"india_bbox": INDIA_BBOX, "shared_point_threshold": SHARED_POINT_THRESHOLD,
             "placeholder_values": [0.0, 1.0], "swap_rule": "outside bbox as given, inside bbox when swapped",
             "schema_version": SCHEMA_VERSION}
    status = "IMPORTED" if official else "TEST"

    conn = _connect()
    with conn:
        cur = conn.execute(
            "INSERT INTO import_runs (source_name, source_url, is_official, downloaded_at, imported_at, file_name, "
            "file_sha256, row_count, licence_name, licence_reference, licence_verified, rules_json, summary_json, status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (source_name, source_url, int(official), str(downloaded_at), time.strftime("%Y-%m-%dT%H:%M:%S%z"),
             os.path.basename(path), _sha256(path), len(rows), licence_name, licence_reference,
             int(bool(licence_verified)), json.dumps(rules), json.dumps(summary), status))
        run_id = cur.lastrowid
        conn.executemany("INSERT INTO offices_raw (run_id, row_no, raw_json) VALUES (?,?,?)",
                         [(run_id, i, json.dumps(r, ensure_ascii=False)) for i, r in enumerate(rows, start=1)])
        conn.executemany(
            "INSERT INTO offices (run_id, row_no, pincode, office_name, office_type, delivery, circle, region, "
            "division, postal_district, state, latitude_raw, longitude_raw, latitude, longitude, coord_status, coord_flags) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(run_id, i, n.get("pincode", ""), n.get("office_name"), n.get("office_type"), n.get("delivery"),
              n.get("circle"), n.get("region"), n.get("division"), n.get("postal_district"), n.get("state"),
              n.get("latitude"), n.get("longitude"), c[2], c[3], c[0], json.dumps(c[1]))
             for i, (n, c) in enumerate(zip(norm, classified), start=1)])
    return {"run_id": run_id, "status": status, "is_official": official, **summary}


def activate_run(run_id: int) -> None:
    """Makes an imported official run the one used by the app. Older active runs are kept as SUPERSEDED."""
    conn = _connect()
    row = conn.execute("SELECT is_official, licence_verified, status FROM import_runs WHERE run_id=?",
                       (run_id,)).fetchone()
    if not row:
        raise PinDirectoryError(f"No import run {run_id}.")
    is_official, licence_verified, status = row
    if not is_official or status == "TEST":
        raise PinDirectoryError("Only an official data.gov.in import can be activated.")
    if not licence_verified:
        raise PinDirectoryError("The licence must be verified before this run can be activated.")
    with conn:
        conn.execute("UPDATE import_runs SET status='SUPERSEDED' WHERE status='ACTIVE'")
        conn.execute("UPDATE import_runs SET status='ACTIVE' WHERE run_id=?", (run_id,))
    _PIN_SET_CACHE.pop(store_path(), None)


def get_active_run() -> Optional[Dict[str, Any]]:
    if not store_exists():
        return None
    conn = _connect()
    cur = conn.execute("SELECT * FROM import_runs WHERE status='ACTIVE' ORDER BY run_id DESC LIMIT 1")
    row = cur.fetchone()
    if not row:
        return None
    rec = dict(zip([d[0] for d in cur.description], row))
    rec["rules"] = json.loads(rec.pop("rules_json"))
    rec["summary"] = json.loads(rec.pop("summary_json"))
    return rec


def get_run(run_id: Any) -> Optional[Dict[str, Any]]:
    """Provenance of one import run (read-only; None if unknown or no store yet)."""
    if run_id in (None, "") or not store_exists():
        return None
    cur = _connect().execute("SELECT * FROM import_runs WHERE run_id=?", (int(run_id),))
    row = cur.fetchone()
    if not row:
        return None
    rec = dict(zip([d[0] for d in cur.description], row))
    rec["rules"] = json.loads(rec.pop("rules_json"))
    rec["summary"] = json.loads(rec.pop("summary_json"))
    return rec


def list_runs() -> List[Dict[str, Any]]:
    if not store_exists():
        return []
    cur = _connect().execute("SELECT run_id, source_url, is_official, downloaded_at, imported_at, file_name, "
                             "file_sha256, row_count, licence_verified, status FROM import_runs ORDER BY run_id")
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# ─────────────────────────────────────────────────────────────
#  LOOKUPS
# ─────────────────────────────────────────────────────────────

def normalize_pin(pin: Any) -> str:
    s = "".join(ch for ch in str(pin or "") if ch.isdigit())
    if s.endswith("0") and str(pin).strip().endswith(".0"):     # "110001.0" from spreadsheets
        s = s[:-1]
    return s if len(s) == 6 else ""


def lookup_pin(pin: Any, run_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """All post offices for a PIN in the active run (or a given run), with their coordinate status."""
    p = normalize_pin(pin)
    if not p or not store_exists():
        return []
    if run_id is None:
        active = get_active_run()
        if not active:
            return []
        run_id = active["run_id"]
    cur = _connect().execute(
        "SELECT row_no, pincode, office_name, office_type, delivery, circle, region, division, postal_district, "
        "state, latitude_raw, longitude_raw, latitude, longitude, coord_status, coord_flags "
        "FROM offices WHERE run_id=? AND pincode=? ORDER BY row_no", (run_id, p))
    cols = [d[0] for d in cur.description]
    out = []
    for r in cur.fetchall():
        rec = dict(zip(cols, r))
        rec["coord_flags"] = json.loads(rec["coord_flags"])
        rec["run_id"] = run_id
        out.append(rec)
    return out


_PIN_SET_CACHE: Dict[str, Tuple[int, frozenset]] = {}


def active_pin_set() -> Tuple[Optional[Dict[str, Any]], frozenset]:
    """
    (active run, set of all its PINs) — one read per active run, cached until another run is
    activated. Returns (None, empty set) when no official directory is active.
    """
    active = get_active_run()
    if not active:
        return None, frozenset()
    path = store_path()
    cached = _PIN_SET_CACHE.get(path)
    if cached and cached[0] == active["run_id"]:
        return active, cached[1]
    pins = frozenset(r[0] for r in _connect().execute(
        "SELECT DISTINCT pincode FROM offices WHERE run_id=?", (active["run_id"],)))
    _PIN_SET_CACHE[path] = (active["run_id"], pins)
    return active, pins


def pin_exists(pin: Any) -> Optional[bool]:
    """True / False against the active official directory; None when no directory is active."""
    active = get_active_run()
    if not active:
        return None
    p = normalize_pin(pin)
    if not p:
        return False
    row = _connect().execute("SELECT 1 FROM offices WHERE run_id=? AND pincode=? LIMIT 1",
                             (active["run_id"], p)).fetchone()
    return row is not None


def original_record(run_id: int, row_no: int) -> Optional[Dict[str, Any]]:
    """The source row exactly as imported (audit trail)."""
    if not store_exists():
        return None
    row = _connect().execute("SELECT raw_json FROM offices_raw WHERE run_id=? AND row_no=?",
                             (run_id, row_no)).fetchone()
    return json.loads(row[0]) if row else None


def validation_report(run_id: int) -> Dict[str, Any]:
    """Counts per coordinate status and per flag, plus the rules used, for one run."""
    conn = _connect()
    run = conn.execute("SELECT rules_json, summary_json FROM import_runs WHERE run_id=?", (run_id,)).fetchone()
    if not run:
        raise PinDirectoryError(f"No import run {run_id}.")
    flags: Counter = Counter()
    for (fl,) in conn.execute("SELECT coord_flags FROM offices WHERE run_id=?", (run_id,)):
        for f in json.loads(fl):
            flags[f.split("_by_")[0] if f.startswith("shared_by_") else f] += 1
    return {"rules": json.loads(run[0]), "summary": json.loads(run[1]), "flag_counts": dict(flags)}
