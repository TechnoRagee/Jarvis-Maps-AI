"""
spatial_engine.py
-----------------
Spatial queries: the RTree index selects candidates by bounding box, Shapely makes the exact
decision. The RTree stores 32-bit floats (rounded outwards), so it can only add candidates,
never lose one; the exact check removes the extras.

Only rows of ACTIVE runs are returned.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List

from shapely.geometry import Point, box
from shapely.prepared import prep

from utils.gis.geometry_handler import from_wkb
from utils.gis.gis_database import FEATURE_TABLES, GisDatabaseError


def _check(table: str) -> None:
    if table not in FEATURE_TABLES:
        raise GisDatabaseError(f"Not a GIS feature table: {table}")


def bbox_candidates(conn: sqlite3.Connection, table: str, minx: float, miny: float,
                    maxx: float, maxy: float, active_only: bool = True) -> List[int]:
    """fids whose bounding box intersects the given box (RTree only, no exact check)."""
    _check(table)
    join = "JOIN dataset_import_runs d ON d.run_id = t.run_id" if active_only else ""
    active = " AND d.status = 'ACTIVE'" if active_only else ""
    sql = (f"SELECT t.fid FROM {table}_rtree r JOIN {table} t ON t.fid = r.id {join} "
           f"WHERE r.maxx >= ? AND r.minx <= ? AND r.maxy >= ? AND r.miny <= ?{active}")
    return [int(r[0]) for r in conn.execute(sql, (minx, maxx, miny, maxy))]


def _rows(conn: sqlite3.Connection, table: str, fids: List[int]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for i in range(0, len(fids), 500):
        chunk = fids[i:i + 500]
        marks = ",".join("?" for _ in chunk)
        out += [dict(r) for r in conn.execute(f"SELECT * FROM active_{table} WHERE fid IN ({marks})", chunk)]
    return out


def features_containing_point(conn: sqlite3.Connection, table: str, lon: float, lat: float) -> List[Dict[str, Any]]:
    """Active features whose geometry covers the point (boundary included)."""
    pt = Point(lon, lat)
    rows = _rows(conn, table, bbox_candidates(conn, table, lon, lat, lon, lat))
    return [r for r in rows if r["geom_wkb"] is not None and from_wkb(r["geom_wkb"]).covers(pt)]


def features_intersecting_bbox(conn: sqlite3.Connection, table: str, minx: float, miny: float,
                               maxx: float, maxy: float) -> List[Dict[str, Any]]:
    """Active features whose geometry really intersects the box."""
    area = prep(box(minx, miny, maxx, maxy))
    rows = _rows(conn, table, bbox_candidates(conn, table, minx, miny, maxx, maxy))
    return [r for r in rows if r["geom_wkb"] is not None and area.intersects(from_wkb(r["geom_wkb"]))]
