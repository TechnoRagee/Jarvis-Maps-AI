"""
geometry_handler.py
-------------------
Geometry storage helpers: Shapely <-> WKB, GeoJSON input, bounding boxes, validity.

- Geometries are stored as WKB (2D) in WGS84 (EPSG:4326, x = longitude, y = latitude).
- Invalid geometries are never repaired silently: validate() reports the reason, and
  repaired() returns a repaired copy only when the caller asks for it, so the caller can
  record a quality issue.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Optional, Tuple

import shapely
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry
from shapely.validation import explain_validity


class GeometryError(ValueError):
    pass


def from_geojson(obj: Any) -> BaseGeometry:
    """GeoJSON geometry (dict or JSON text) -> Shapely geometry."""
    if isinstance(obj, str):
        obj = json.loads(obj)
    if isinstance(obj, dict) and obj.get("type") == "Feature":
        obj = obj.get("geometry")
    if not isinstance(obj, dict) or "type" not in obj:
        raise GeometryError("Not a GeoJSON geometry")
    return shape(obj)


def to_wkb(geom: BaseGeometry) -> bytes:
    return shapely.to_wkb(geom, output_dimension=2, include_srid=False)


def from_wkb(data: bytes) -> BaseGeometry:
    return shapely.from_wkb(data)


def wkb_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def bbox(geom: BaseGeometry) -> Tuple[float, float, float, float]:
    minx, miny, maxx, maxy = geom.bounds
    return float(minx), float(miny), float(maxx), float(maxy)


def in_wgs84_range(geom: BaseGeometry) -> bool:
    minx, miny, maxx, maxy = bbox(geom)
    return -180.0 <= minx <= maxx <= 180.0 and -90.0 <= miny <= maxy <= 90.0


def validate(geom: BaseGeometry) -> Tuple[bool, str]:
    """(is_valid, reason). Empty geometries are invalid."""
    if geom is None or geom.is_empty:
        return False, "Empty geometry"
    if not geom.is_valid:
        return False, explain_validity(geom)
    return True, "Valid Geometry"


def repaired(geom: BaseGeometry) -> BaseGeometry:
    """An explicitly requested repair (shapely.make_valid). The caller records the change."""
    return shapely.make_valid(geom)


def storage_fields(geom: Optional[BaseGeometry]) -> Dict[str, Any]:
    """Column values for a feature row: geom_wkb, geom_type, bbox and geom_valid.

    The geometry must already be in WGS84. Out-of-range coordinates are refused (they mean
    the CRS was wrong), invalid geometries are stored with geom_valid = 0, unchanged.
    """
    if geom is None:
        return {"geom_wkb": None, "geom_type": None, "minx": None, "miny": None,
                "maxx": None, "maxy": None, "geom_valid": None}
    if geom.is_empty:
        raise GeometryError("Empty geometry")
    if not in_wgs84_range(geom):
        raise GeometryError(f"Coordinates outside WGS84 range: bounds={geom.bounds}")
    valid, _ = validate(geom)
    minx, miny, maxx, maxy = bbox(geom)
    return {"geom_wkb": to_wkb(geom), "geom_type": geom.geom_type, "minx": minx, "miny": miny,
            "maxx": maxx, "maxy": maxy, "geom_valid": 1 if valid else 0}
