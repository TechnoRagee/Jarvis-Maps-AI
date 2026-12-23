"""
gis_deduplication.py
--------------------
Duplicate detection for GIS imports. Reuses the name comparison key of utils.area_dedup
(the Area Explorer rules), and never decides on names alone:

- same source feature ID twice                        -> duplicate (always)
- same normalised name + same level + overlapping     -> duplicate candidate
  geometry (IoU >= NAME_IOU_MIN)
- same normalised name + same level, no overlap       -> flagged only (different places can
                                                         share a name)
- different names, nearly identical geometry          -> duplicate candidate
  (IoU >= GEOMETRY_IOU_MIN)

Nothing is merged or deleted here; the validator records the findings.
"""

from __future__ import annotations

from itertools import combinations
from typing import Any, Dict, List, Optional

from shapely.geometry.base import BaseGeometry

from utils.area_dedup import name_key

NAME_IOU_MIN = 0.10
GEOMETRY_IOU_MIN = 0.80


def iou(a: Optional[BaseGeometry], b: Optional[BaseGeometry]) -> float:
    # Invalid geometries are reported by the validator; overlap is not computed on them.
    if a is None or b is None or a.is_empty or b.is_empty or not a.is_valid or not b.is_valid:
        return 0.0
    if not a.intersects(b):
        return 0.0
    union = a.union(b).area
    return float(a.intersection(b).area / union) if union else 0.0


def find_duplicates(units: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """units: dicts with feature_id, source_feature_id, name, level, geom (Shapely or None)."""
    findings: List[Dict[str, Any]] = []
    seen: Dict[str, str] = {}
    for u in units:
        sfid = str(u.get("source_feature_id"))
        if sfid in seen:
            findings.append({"kind": "SAME_SOURCE_ID", "severity": "ERROR",
                             "a": seen[sfid], "b": u["feature_id"], "detail": {"source_feature_id": sfid}})
        else:
            seen[sfid] = u["feature_id"]
    for a, b in combinations(units, 2):
        if a.get("level") != b.get("level"):
            continue
        same_name = bool(a.get("name")) and name_key(a.get("name") or "") == name_key(b.get("name") or "")
        overlap = iou(a.get("geom"), b.get("geom"))
        if same_name and overlap >= NAME_IOU_MIN:
            findings.append({"kind": "SAME_NAME_OVERLAPPING", "severity": "ERROR", "a": a["feature_id"],
                             "b": b["feature_id"], "detail": {"name": a.get("name"), "iou": round(overlap, 4)}})
        elif same_name:
            findings.append({"kind": "SAME_NAME_SEPARATE", "severity": "WARNING", "a": a["feature_id"],
                             "b": b["feature_id"], "detail": {"name": a.get("name"), "iou": round(overlap, 4)}})
        elif overlap >= GEOMETRY_IOU_MIN:
            findings.append({"kind": "SAME_GEOMETRY", "severity": "ERROR", "a": a["feature_id"],
                             "b": b["feature_id"], "detail": {"names": [a.get("name"), b.get("name")],
                                                              "iou": round(overlap, 4)}})
    return findings
