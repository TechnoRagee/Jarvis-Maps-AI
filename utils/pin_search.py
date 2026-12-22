"""
pin_search.py
-------------
Search By Pincode using validated post-office coordinates (Phase 4, Stage 3).

How the search area is built
- With an ACTIVE official directory: every post office of the PIN is considered; only
  offices whose coordinates are VALID are used. SUSPECT_SHARED, SWAPPED, MISSING, INVALID,
  PLACEHOLDER and OUTSIDE_INDIA offices are excluded with their status recorded.
- An office outside the verified boundary of its own state (local boundary files only, ~2 km
  tolerance) is excluded: its coordinates cannot be right.
- With 3 or more usable offices, an office more than OUTLIER_KM from the median of the others
  is excluded as an outlier (recorded; the directory itself is never changed).
- A remaining search area wider than WIDE_AREA_KM is flagged ("wide_area") for review.
- The search area is the bounding box of the used office points plus SEARCH_MARGIN_DEG.

What it is NOT
- Not a PIN delivery boundary: polygon_geom is always None, so strict filtering falls back to
  the state boundary.
- Postal district labels are never returned as the district.
- No PIN is ever assigned to anything.

Fallbacks (always labelled in the provenance)
- No official directory active, or the PIN exists but has no usable office point:
  the earlier Nominatim postal-code search (fetch_pincode_boundary) is used.
- PIN not in the active official directory: no search area (and no network call).
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from typing import Any, Callable, Dict, List, Optional

SEARCH_MARGIN_DEG = 0.02      # ~2.2 km around the outermost used office points
OUTLIER_KM = 10.0             # used offices this far from the median of the others are excluded
STATE_TOLERANCE_DEG = 0.02    # ~2 km tolerance when checking an office against its state boundary
WIDE_AREA_KM = 25.0           # a search area wider than this is flagged for review

METHOD_OFFICIAL = "official_post_office_points"
METHOD_FALLBACK = "nominatim_postalcode_fallback"
METHOD_NONE = "no_search_area"


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin(math.radians(lat2 - lat1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


def _empty(pin: str, status: str, note: str, **meta: Any) -> Dict[str, Any]:
    return {"bbox": None, "area_id": None, "polygon_geom": None, "display": f"PIN {pin}",
            "state": "", "state_code": "", "district": "",
            "pin_search": {"pin": pin, "method": METHOD_NONE, "status": status, "note": note, **meta}}


def _local_state_polygon(state_code: str):
    """The verified state outline from boundaries/states/<CODE>.json if it exists locally
    (no network lookup and nothing written)."""
    import json
    import os
    if not state_code:
        return None
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "boundaries", "states", f"{state_code}.json")
    if not os.path.isfile(path):
        return None
    try:
        from shapely.geometry import shape
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not data.get("verified"):
            return None
        g = shape(data["polygon_geom"])
        return (g if g.is_valid else g.buffer(0)).buffer(STATE_TOLERANCE_DEG)
    except Exception:
        return None


def describe(meta: Optional[Dict[str, Any]]) -> str:
    """One-line provenance for a PIN search (used on results and in exports)."""
    if not meta:
        return ""
    pin = meta.get("pin", "")
    if meta.get("method") == METHOD_OFFICIAL:
        used, total = len(meta.get("offices_used", [])), meta.get("offices_total", 0)
        return (f"PIN {pin}: search area around {used} of {total} official post-office point(s) "
                f"[{meta.get('directory', '')}]; a search area, not a PIN boundary")
    if meta.get("method") == METHOD_FALLBACK:
        return f"PIN {pin}: Nominatim postal-code search ({meta.get('reason', '')}); not a PIN boundary"
    return f"PIN {pin}: no search area ({meta.get('status', '')})"


def resolve_pin_search(pin: Any, state_code: str = "",
                       log: Optional[Callable[[str, str], None]] = None) -> Dict[str, Any]:
    """Returns a boundary-like dict for fetch_areas (bbox, no polygon) plus 'pin_search' provenance."""
    from utils.pin_directory import get_active_run, lookup_pin, normalize_pin
    from utils.pin_validation import directory_label
    from utils.area_explorer import fetch_pincode_boundary, normalize_state_code

    def _log(msg: str, level: str = "info") -> None:
        if log:
            log(msg, level)

    p = normalize_pin(pin)
    if not p:
        _log(f"❌ '{pin}' is not a 6-digit Indian PIN code.", "error")
        return _empty(str(pin), "MALFORMED", "Not a 6-digit PIN.")

    def _fallback(reason: str, **extra: Any) -> Dict[str, Any]:
        _log(f"[PIN] {reason} — using the Nominatim postal-code search instead.", "warn")
        b = fetch_pincode_boundary(p, state_code=state_code, log_callback=log)
        b = dict(b)
        b["polygon_geom"] = None
        b["pin_search"] = {"pin": p, "method": METHOD_FALLBACK, "status": "FALLBACK", "reason": reason,
                           "note": "Box around Nominatim's point for the PIN; not a PIN boundary.", **extra}
        return b

    active = get_active_run()
    if not active:
        return _fallback("no official PIN directory is active")

    offices = lookup_pin(p)
    label = directory_label(active)
    if not offices:
        _log(f"❌ PIN {p} is not in the official PIN directory ({label}). No search area.", "error")
        return _empty(p, "NOT_IN_DIRECTORY", "The PIN is not listed in the active official directory.",
                      run_id=active["run_id"], directory=label)

    used = [o for o in offices if o["coord_status"] == "VALID"]
    excluded: List[Dict[str, Any]] = [
        {"office_name": o["office_name"], "row_no": o["row_no"], "coord_status": o["coord_status"],
         "reason": ",".join(o["coord_flags"]) or o["coord_status"].lower()}
        for o in offices if o["coord_status"] != "VALID"]

    # Offices outside their own state's verified boundary cannot be right
    state_polys: Dict[str, Any] = {}
    in_state = []
    for o in used:
        sc_o = normalize_state_code(str(o.get("state") or ""))[0]
        if sc_o not in state_polys:
            state_polys[sc_o] = _local_state_polygon(sc_o)
        poly = state_polys[sc_o]
        if poly is not None:
            from shapely.geometry import Point
            if not poly.covers(Point(o["longitude"], o["latitude"])):
                excluded.append({"office_name": o["office_name"], "row_no": o["row_no"], "coord_status": "VALID",
                                 "reason": f"outside_stated_state_boundary_{sc_o}"})
                continue
        in_state.append(o)
    used = in_state

    if len(used) >= 3:
        mlat = statistics.median(o["latitude"] for o in used)
        mlon = statistics.median(o["longitude"] for o in used)
        keep = []
        for o in used:
            d = _km(mlat, mlon, o["latitude"], o["longitude"])
            if d > OUTLIER_KM:
                excluded.append({"office_name": o["office_name"], "row_no": o["row_no"], "coord_status": "VALID",
                                 "reason": f"outlier_{d:.1f}km_from_other_offices"})
            else:
                keep.append(o)
        used = keep

    if not used:
        return _fallback("the PIN is in the official directory but none of its post offices has a usable point",
                         run_id=active["run_id"], directory=label, offices_total=len(offices),
                         offices_excluded=excluded)

    lats = [o["latitude"] for o in used]
    lons = [o["longitude"] for o in used]
    bbox = [min(lats) - SEARCH_MARGIN_DEG, min(lons) - SEARCH_MARGIN_DEG,
            max(lats) + SEARCH_MARGIN_DEG, max(lons) + SEARCH_MARGIN_DEG]

    sc, sn = normalize_state_code(state_code)
    if not sc:
        common = Counter(str(o.get("state") or "").strip() for o in used if o.get("state")).most_common(1)
        if common:
            sc, sn = normalize_state_code(common[0][0])

    height_km = (bbox[2] - bbox[0]) * 111.32
    width_km = (bbox[3] - bbox[1]) * 111.32 * math.cos(math.radians((bbox[0] + bbox[2]) / 2))
    wide = max(height_km, width_km) > WIDE_AREA_KM
    if wide:
        _log(f"⚠️ PIN {p}: search area is {height_km:.0f} x {width_km:.0f} km; the post-office points are far "
             "apart. Check the result.", "warn")
    meta = {
        "pin": p, "method": METHOD_OFFICIAL, "status": "OK", "run_id": active["run_id"], "directory": label,
        "area_km": [round(height_km, 1), round(width_km, 1)], "wide_area": wide,
        "offices_total": len(offices),
        "offices_used": [{"office_name": o["office_name"], "row_no": o["row_no"],
                          "latitude": o["latitude"], "longitude": o["longitude"]} for o in used],
        "offices_excluded": excluded,
        "margin_deg": SEARCH_MARGIN_DEG, "outlier_km": OUTLIER_KM,
        "note": "Bounding box of the used post-office points plus a margin. A search area, not a PIN boundary.",
    }
    _log(f"[PIN] PIN {p}: searching around {len(used)} of {len(offices)} official post-office point(s)"
         + (f"; {len(excluded)} excluded" if excluded else "") + ".", "info")
    return {"bbox": bbox, "area_id": None, "polygon_geom": None, "display": f"PIN {p}",
            "state": sn or "", "state_code": sc or "", "district": "", "pin_search": meta}
