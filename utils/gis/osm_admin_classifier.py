"""
osm_admin_classifier.py
-----------------------
Classifies OpenStreetMap administrative boundaries at levels 8-10 (layer "admin8-10" of
tools/fetch_osm_localities.py). In Delhi these levels mix municipal bodies, municipal zones,
colonies and a few non-settlements, so the admin level alone is not used to decide.

Classes (approved mapping, 2026-12-23):
  municipality      the state's municipal bodies, listed by OSM relation in MUNICIPAL_BODIES
                    (identified because their outlines together make up the state)
  municipal_zone    level 9 outline that is the same shape as an active district
                    (IoU >= ZONE_DISTRICT_IOU_MIN); parent = the municipal body that holds it
  locality          any other named level 8-10 boundary (imported like P3 localities)
  already_locality  in the P3 localities download already (same OSM element)
  excluded          not a settlement (tags amenity / leisure / natural / opening_hours /
                    operator, or listed in NON_SETTLEMENTS), unnamed, landuse other than
                    residential / industrial (commercial, retail, military, farmyard ... - the
                    rule of the P3 localities download), or geometry that cannot be built
Nothing is labelled a ward: none of these are the current MCD wards.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Tuple

from utils.gis.gis_deduplication import iou

ZONE_DISTRICT_IOU_MIN = 0.98

MUNICIPAL_BODIES: Dict[str, Dict[str, str]] = {
    "DL": {
        "relation/21180767": "Municipal Corporation of Delhi",
        "relation/21180662": "New Delhi Municipal Council",
        "relation/3492183": "Delhi Cantonment Board",
    },
}
ZONE_LABEL = {"DL": "MCD zone"}
ZONE_PARENT = {"DL": "relation/21180767"}          # the zones belong to the MCD

NON_SETTLEMENT_TAGS = ("amenity", "leisure", "natural", "opening_hours", "operator", "tourism", "aeroway")
NON_SETTLEMENTS: Dict[str, Dict[str, str]] = {        # untagged, identified by name (approved list)
    "DL": {
        "relation/3866238": "forest (Mamurpur Forest)",
        "relation/3888866": "transport facility (Azadpur Transport Centre)",
    },
}
LOCALITY_LANDUSE = ("residential", "industrial")


def classify(element: Dict[str, Any], geom, state: str, districts: Iterable[Dict[str, Any]],
             locality_ids: Iterable[str] = ()) -> Tuple[str, Dict[str, Any]]:
    """(class, details). districts: active district dicts with feature_id, name, geom."""
    tags = element.get("tags", {})
    sfid = f"{element['type']}/{element['id']}"
    if f"osm:{sfid}" in set(locality_ids):
        return "already_locality", {}
    if not str(tags.get("name") or "").strip():
        return "excluded", {"reason": "no name"}
    if geom is None:
        return "excluded", {"reason": "geometry cannot be built"}
    body = MUNICIPAL_BODIES.get(state, {}).get(sfid)
    if body:
        return "municipality", {"body": body}
    found = [k for k in NON_SETTLEMENT_TAGS if tags.get(k)]
    if found:
        return "excluded", {"reason": "not a settlement (tags: " + ", ".join(f"{k}={tags[k]}" for k in found) + ")"}
    listed = NON_SETTLEMENTS.get(state, {}).get(sfid)
    if listed:
        return "excluded", {"reason": f"not a settlement: {listed}"}
    landuse = str(tags.get("landuse") or "").lower()
    if landuse and landuse not in LOCALITY_LANDUSE:
        return "excluded", {"reason": f"landuse={landuse}: not a residential or industrial area "
                                      "(same rule as the P3 localities download)"}
    if tags.get("admin_level") == "9" and geom.geom_type in ("Polygon", "MultiPolygon") and geom.is_valid:
        best: Optional[Tuple[float, Dict[str, Any]]] = None
        for d in districts:
            v = iou(geom, d["geom"])
            if best is None or v > best[0]:
                best = (v, d)
        if best and best[0] >= ZONE_DISTRICT_IOU_MIN:
            return "municipal_zone", {"same_shape_as_district": best[1]["feature_id"],
                                      "district_name": best[1]["name"], "iou": round(best[0], 5)}
    note = {}
    if tags.get("admin_level") == "8":
        note["note"] = "OSM admin_level 8 but not a municipal body; imported as a locality"
    return "locality", note
