"""
coordinate_transformer.py
-------------------------
Coordinate reference system handling with PyProj.

- Storage and interchange CRS: WGS84, EPSG:4326, axis order (longitude, latitude).
- Areas and lengths: geodesic, on the WGS84 ellipsoid (pyproj.Geod), exact for any size.
- Buffers and planar distances: the UTM zone of the geometry (EPSG:32642-32647 cover India;
  Delhi is EPSG:32643).
"""

from __future__ import annotations

from functools import lru_cache
from typing import Tuple

from pyproj import CRS, Geod, Transformer
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as _shapely_transform

from utils.gis.gis_config import STORAGE_EPSG

_GEOD = Geod(ellps="WGS84")


@lru_cache(maxsize=64)
def _transformer(src: str, dst: str) -> Transformer:
    return Transformer.from_crs(CRS.from_user_input(src), CRS.from_user_input(dst), always_xy=True)


def normalise_crs(crs: str) -> str:
    """'epsg:4326', 4326, 'EPSG:4326' -> 'EPSG:4326' (or the authority string PyProj reports)."""
    c = CRS.from_user_input(crs)
    auth = c.to_authority()
    return f"{auth[0]}:{auth[1]}" if auth else c.to_wkt()


def transform(geom: BaseGeometry, src_crs: str, dst_crs: str) -> BaseGeometry:
    if normalise_crs(src_crs) == normalise_crs(dst_crs):
        return geom
    t = _transformer(src_crs, dst_crs)
    return _shapely_transform(t.transform, geom)


def to_wgs84(geom: BaseGeometry, src_crs: str) -> BaseGeometry:
    return transform(geom, src_crs, f"EPSG:{STORAGE_EPSG}")


def utm_epsg_for(lon: float, lat: float) -> int:
    """WGS84 / UTM zone EPSG code for a point (326xx north, 327xx south)."""
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        raise ValueError(f"Not a WGS84 coordinate: {lon}, {lat}")
    zone = min(int((lon + 180.0) // 6.0) + 1, 60)
    return (32600 if lat >= 0 else 32700) + zone


def to_utm(geom: BaseGeometry) -> Tuple[BaseGeometry, int]:
    """Projects a WGS84 geometry into the UTM zone of its centroid."""
    c = geom.centroid
    epsg = utm_epsg_for(c.x, c.y)
    return transform(geom, f"EPSG:{STORAGE_EPSG}", f"EPSG:{epsg}"), epsg


def geodesic_area_m2(geom: BaseGeometry) -> float:
    """Area on the WGS84 ellipsoid, in m² (positive)."""
    area, _ = _GEOD.geometry_area_perimeter(geom)
    return abs(area)


def geodesic_length_m(geom: BaseGeometry) -> float:
    """Length of lines (or perimeter of polygons) on the WGS84 ellipsoid, in metres."""
    return float(_GEOD.geometry_length(geom))


def geodesic_distance_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    _, _, dist = _GEOD.inv(lon1, lat1, lon2, lat2)
    return float(dist)
