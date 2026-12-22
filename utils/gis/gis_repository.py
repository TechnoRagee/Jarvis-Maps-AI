"""
gis_repository.py
-----------------
Writes rows into a staging database and reads active rows from the live database.

Writes are meant for staging databases only (the importer); the live database receives
rows only through activation (gis_importer.activate_run). Every write names its run, and
the feature ID is deterministic: "<source_id>:<source_feature_id>". A feature without a
source ID is refused, so no identifier is ever invented.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional

from shapely.geometry.base import BaseGeometry

from utils.gis import geometry_handler as gh
from utils.gis.coordinate_transformer import normalise_crs, to_wgs84
from utils.gis.gis_database import FEATURE_TABLES, GisDatabaseError, utc_now

_COMMON = {"fid", "feature_id", "run_id", "source_feature_id", "name", "geom_wkb", "geom_type",
           "src_crs", "minx", "miny", "maxx", "maxy", "geom_valid", "attributes_json", "imported_at"}
_columns_cache: Dict[str, set] = {}


def _table_columns(conn: sqlite3.Connection, table: str) -> set:
    if table not in FEATURE_TABLES:
        raise GisDatabaseError(f"Not a GIS feature table: {table}")
    if table not in _columns_cache:
        _columns_cache[table] = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    return _columns_cache[table]


def make_feature_id(source_id: str, source_feature_id: Any) -> str:
    sfid = "" if source_feature_id is None else str(source_feature_id).strip()
    if not source_id or not sfid:
        raise GisDatabaseError("A feature needs its source ID; identifiers are never invented.")
    return f"{source_id}:{sfid}"


def _run_source(conn: sqlite3.Connection, run_id: int) -> str:
    row = conn.execute("SELECT source_id, status FROM dataset_import_runs WHERE run_id = ?",
                       (run_id,)).fetchone()
    if not row:
        raise GisDatabaseError(f"Unknown run {run_id}")
    if row[1] != "STAGING":
        raise GisDatabaseError(f"Run {run_id} is {row[1]}; rows can only be added while STAGING")
    return row[0]


def insert_feature(conn: sqlite3.Connection, table: str, run_id: int, *,
                   source_feature_id: Any, geometry: Optional[BaseGeometry] = None,
                   src_crs: str = "EPSG:4326", name: Optional[str] = None,
                   attributes: Optional[Dict[str, Any]] = None, **fields: Any) -> int:
    """Inserts one feature (geometry in `src_crs`, converted to WGS84). Returns its fid."""
    cols = _table_columns(conn, table)
    unknown = set(fields) - (cols - _COMMON)
    if unknown:
        raise GisDatabaseError(f"Unknown columns for {table}: {sorted(unknown)}")
    source_id = _run_source(conn, run_id)
    geom = to_wgs84(geometry, src_crs) if geometry is not None else None
    row: Dict[str, Any] = {
        "feature_id": make_feature_id(source_id, source_feature_id),
        "run_id": run_id,
        "source_feature_id": str(source_feature_id),
        "name": name,
        "src_crs": normalise_crs(src_crs),
        "attributes_json": json.dumps(attributes or {}, ensure_ascii=False, sort_keys=True),
        "imported_at": utc_now(),
    }
    row.update(gh.storage_fields(geom))
    row.update(fields)
    names = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    cur = conn.execute(f"INSERT INTO {table} ({names}) VALUES ({marks})", list(row.values()))
    return int(cur.lastrowid)


def insert_name(conn: sqlite3.Connection, run_id: int, entity_table: str, entity_feature_id: str,
                name: str, name_type: str = "primary", lang: Optional[str] = None) -> int:
    _run_source(conn, run_id)
    cur = conn.execute(
        "INSERT INTO alternate_names (run_id, entity_table, entity_feature_id, name, lang, name_type, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run_id, entity_table, entity_feature_id, name, lang, name_type, utc_now()))
    return int(cur.lastrowid)


def insert_relationship(conn: sqlite3.Connection, run_id: int, child_table: str, child_feature_id: str,
                        parent_table: str, parent_feature_id: str, relation: str, method: str,
                        confidence: str, distance_m: Optional[float] = None) -> int:
    _run_source(conn, run_id)
    cur = conn.execute(
        "INSERT INTO locality_relationships (run_id, child_table, child_feature_id, parent_table, "
        "parent_feature_id, relation, method, confidence, distance_m, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, child_table, child_feature_id, parent_table, parent_feature_id, relation, method,
         confidence, distance_m, utc_now()))
    return int(cur.lastrowid)


def add_quality_issue(conn: sqlite3.Connection, run_id: int, severity: str, rule: str,
                      entity_table: Optional[str] = None, entity_feature_id: Optional[str] = None,
                      detail: Optional[Dict[str, Any]] = None) -> int:
    cur = conn.execute(
        "INSERT INTO quality_issues (run_id, entity_table, entity_feature_id, severity, rule, detail_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run_id, entity_table, entity_feature_id, severity, rule,
         json.dumps(detail or {}, ensure_ascii=False, sort_keys=True), utc_now()))
    return int(cur.lastrowid)


def get_active_feature(conn: sqlite3.Connection, table: str, feature_id: str) -> Optional[Dict[str, Any]]:
    _table_columns(conn, table)
    row = conn.execute(f"SELECT * FROM active_{table} WHERE feature_id = ?", (feature_id,)).fetchone()
    return dict(row) if row else None


def count_active(conn: sqlite3.Connection, table: str) -> int:
    _table_columns(conn, table)
    return int(conn.execute(f"SELECT COUNT(*) FROM active_{table}").fetchone()[0])


def feature_counts(conn: sqlite3.Connection, run_id: int) -> Dict[str, int]:
    """Rows of one run in every run-data table (features, names, relationships ...)."""
    from utils.gis.gis_database import RUN_DATA_TABLES
    return {t: int(conn.execute(f"SELECT COUNT(*) FROM {t} WHERE run_id = ?", (run_id,)).fetchone()[0])
            for t in RUN_DATA_TABLES}


def list_runs(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM dataset_import_runs ORDER BY run_id")]
