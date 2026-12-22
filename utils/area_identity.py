"""
area_identity.py
----------------
Deterministic Unique IDs (A5) and Display Names (A4) for Area Explorer records (Phase 3).

Unique ID — the same place gets the same ID on every run:
  OSM-N-123 / OSM-W-123 / OSM-R-123   OpenStreetMap node / way / relation ID
  GMP-ChIJ...                          Google place ID found in the record's Maps URL
  GMF-0x...:0x...                      Google feature ID found in the Maps URL
  GEO-<12 hex>                         fallback: hash of the name key and a ~38 m geohash cell
Records with no name and no coordinates get no ID (nothing is invented). If two kept
records still share an ID, later ones get "-2", "-3" in record order.

Display Name — equal to the original name unless two or more kept records share a name.
Then it adds only resolved context: "Name (Parent Area, District)". If that is not
enough to tell them apart, the Unique ID is appended. The original "name" is never changed.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional

_GEOHASH_BASE32 = "0123456789bcdefghjkmnpqrstuvwxyz"


def geohash(lat: float, lon: float, precision: int = 8) -> str:
    """Standard geohash (precision 8 ~ 38 m x 19 m)."""
    lat_rng, lon_rng = [-90.0, 90.0], [-180.0, 180.0]
    bits, bit, ch, even, out = [16, 8, 4, 2, 1], 0, 0, True, []
    while len(out) < precision:
        rng, val = (lon_rng, lon) if even else (lat_rng, lat)
        mid = (rng[0] + rng[1]) / 2
        if val >= mid:
            ch |= bits[bit]
            rng[0] = mid
        else:
            rng[1] = mid
        even = not even
        if bit < 4:
            bit += 1
        else:
            out.append(_GEOHASH_BASE32[ch])
            bit, ch = 0, 0
    return "".join(out)


def _osm_id(rec: Dict[str, Any]) -> Optional[str]:
    raw = str(rec.get("osm_id") or "").strip()
    m = re.fullmatch(r"(node|way|relation|n|w|r)[/:\-]?(\d+)", raw, re.I)
    if m:
        return f"OSM-{m.group(1)[0].upper()}-{m.group(2)}"
    if raw.isdigit():
        t = str(rec.get("osm_type") or "").lower()[:1]
        if t in ("n", "w", "r"):
            return f"OSM-{t.upper()}-{raw}"
    return None


def unique_id(rec: Dict[str, Any]) -> str:
    """Deterministic ID from the record's own source identifiers (see module docstring)."""
    oid = _osm_id(rec)
    if oid:
        return oid
    url = str(rec.get("google_maps_url") or rec.get("maps_url") or "")
    m = re.search(r"!19s(ChIJ[\w-]+)", url)
    if m:
        return f"GMP-{m.group(1)}"
    m = re.search(r"!1s(0x[0-9a-f]+:0x[0-9a-f]+)", url, re.I)
    if m:
        return f"GMF-{m.group(1).lower()}"
    try:
        lat, lon = float(rec.get("latitude") or 0), float(rec.get("longitude") or 0)
    except (TypeError, ValueError):
        lat = lon = 0.0
    from utils.area_dedup import name_key
    key = name_key(rec.get("name", ""))
    if not key and not (lat and lon):
        return ""
    cell = geohash(lat, lon, 8) if (lat and lon) else "nocoord"
    return "GEO-" + hashlib.sha1(f"{key}|{cell}".encode("utf-8")).hexdigest()[:12]


def assign_unique_ids(records: List[Dict[str, Any]]) -> None:
    """Sets rec["unique_id"] on every record; disambiguates rare collisions by order."""
    seen: Dict[str, int] = {}
    for r in records:
        uid = unique_id(r)
        if uid:
            n = seen.get(uid, 0) + 1
            seen[uid] = n
            if n > 1:
                uid = f"{uid}-{n}"
        r["unique_id"] = uid


def assign_display_names(records: List[Dict[str, Any]], city: str = "") -> None:
    """Sets rec["display_name"]; only same-name records get resolved context added."""
    from utils.area_dedup import name_key
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for r in records:
        k = name_key(r.get("name", ""), city) or str(r.get("name", "")).strip().lower()
        groups.setdefault(k, []).append(r)
    for members in groups.values():
        if len(members) == 1:
            members[0]["display_name"] = members[0].get("name", "")
            continue
        labels = []
        for r in members:
            name = str(r.get("name", "")).strip()
            ctx = []
            parent = str(r.get("parent_area") or "").strip()
            if parent and parent.lower() != name.lower():
                ctx.append(parent)
            district = str(r.get("district") or "").strip()
            if district and district.lower() not in {c.lower() for c in ctx}:
                ctx.append(district)
            labels.append(f"{name} ({', '.join(ctx)})" if ctx else name)
        counts: Dict[str, int] = {}
        for lab in labels:
            counts[lab.lower()] = counts.get(lab.lower(), 0) + 1
        for r, lab in zip(members, labels):
            if counts[lab.lower()] > 1 and r.get("unique_id"):
                lab = f"{lab} [{r['unique_id']}]"
            r["display_name"] = lab


def assign_identity(records: List[Dict[str, Any]], city: str = "") -> None:
    assign_unique_ids(records)
    assign_display_names(records, city)
