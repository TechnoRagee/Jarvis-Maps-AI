"""
locality_resolver.py
--------------------
Offline Parent Area and District resolution for Area Explorer results (Phase 2, B1/B2).

Parent Area, in order of preference:
  1. The smallest OSM locality polygon that contains the record      -> HIGH
  2. A parent the record's own source supplied (OSM address tags,
     Google Maps card address, Nominatim reverse geocode)           -> LOW
  3. The nearest OSM locality (polygon edge or point) within 1 km    -> LOW,
     with the distance recorded in Parent Source
  4. Nothing found: Parent Area is left blank                        -> NOT_FOUND
Nothing is invented: every value comes from a named source, recorded in "parent_source".

District:
  The verified OSM district boundaries (boundaries/admin/<STATE>/districts.geojson) are the
  primary authority (D4): a record inside one gets that district, with "district_source".
  Records outside every boundary keep whatever their source supplied. Tehsil is never
  derived here (OSM has no sub-district boundaries for Delhi).

Uses only shapely (STRtree) and in-memory data; no network, no database.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from utils.area_dedup import name_key, type_class, source_id

NEAREST_LOCALITY_MAX_M = 1000.0
MAX_PARENT_AREA_KM2 = 60.0          # larger outlines (whole city / municipal bodies) are not localities
CONF_HIGH, CONF_LOW, CONF_NOT_FOUND = "HIGH", "LOW", "NOT_FOUND"

# Settlement types that can never be a parent locality
_NON_PARENT_TYPES = {"society", "market_mandi", "industrial_area", "institutional", "town",
                     "block", "pocket", "phase", "sector", "gali_lane", "tehsil_taluk", "cantt",
                     "district", "state"}

# Known Delhi district / historic-district polygons that must not act as locality parents
_EXCLUDED_DISTRICT_PARENT_KEYS = {
    "west delhi", "east delhi", "north delhi", "south delhi", "new delhi",
    "central delhi", "central north delhi", "old delhi",
    "north west delhi", "north east delhi", "south west delhi", "south east delhi",
    "shahdara",
}

# Suffix/context words that indicate a genuine locality/street rather than a standalone POI
_LOCALITY_CONTEXT_RE = re.compile(
    r"\b(nagar|vihar|colony|enclave|bagh|puram|puri|ganj|garh|marg|road|rd|lane|gali|"
    r"chowk|bazaar|bazar|market|sector|block|pocket|phase|village|extension|extn|ext|"
    r"estate|kunj|lok|sarai|abad|wala|khurd|kalan|cantt|cantonment|complex)\b",
    re.IGNORECASE,
)

# Clear non-locality POIs, institutions, businesses, residences, and civic landmarks
_NON_LOCALITY_POI_RE = re.compile(
    r"\b("
    r"public school|high school|secondary school|senior secondary|school|vidyalaya|"
    r"college|university|institute of|academy|"
    r"hospital|nursing home|clinic|dispensary|diagnostic|pathology|pharmacy|medical cent(?:er|re)|"
    r"temple|mandir|mosque|masjid|gurudwara|gurdwara|church|cathedral|dargah|shrine|samadhi|"
    r"landfill|dumping ground|flyash dump|cemetery|graveyard|kabristan|crematorium|shamshan|"
    r"bus station|bus stand|bus depot|bus terminal|isbt|metro station|metro depot|railway station|"
    r"gate no\.?\s*\d+|helipad|airport terminal|"
    r"software solutions|private limited|pvt\.?\s*ltd\.?|p\.?\s*ltd\.?|llp|"
    r"office|headquarters|gym|fitness cent(?:er|re)|hotel|resort|marquis|marriott|"
    r"showroom|equipment shop|plant nursery|nursery|shop|petrol pump|gas station|fuel station|"
    r"residence|house|hostel|cow shelter|gaushala|shelter|"
    r"play\s*ground|stadium|police station|fire station|lawn|building"
    r")\b",
    re.IGNORECASE,
)

# Plot/house-code patterns like "P 102" or "S9 Building"
_PLOT_CODE_RE = re.compile(r"^[A-Za-z]{1,2}\s+\d{1,5}[A-Za-z]?$")
_ALPHA_NUM_CODE_RE = re.compile(r"^[A-Za-z]-?\d+[A-Za-z]?$")
_SINGLE_ASCII_LETTER_RE = re.compile(r"^[A-Za-z]$")
_SHORT_LOWER_CONSONANTS_RE = re.compile(r"^[b-df-hj-np-tv-xz]{2,3}$")
_ONLY_DIGITS_OR_PUNCT_RE = re.compile(r"^[\d\s\-_./\\,;:]+$")


def is_gibberish_area_name(name: str) -> bool:
    """Return True for single-letter, pure-number, plot-code, or short consonant-only junk names."""
    s = (name or "").strip()
    if not s:
        return True
    # Never drop non-ASCII (e.g. Hindi/Devanagari) script names as gibberish.
    if any(ord(ch) > 127 for ch in s):
        return False
    if _ONLY_DIGITS_OR_PUNCT_RE.match(s):
        return True
    if _SINGLE_ASCII_LETTER_RE.match(s):
        return True
    if _SHORT_LOWER_CONSONANTS_RE.match(s):
        return True
    if _PLOT_CODE_RE.match(s):
        return True
    return False


def is_non_locality_poi_name(name: str) -> bool:
    """Return True when a name clearly describes a standalone POI/building rather than a locality."""
    s = (name or "").strip()
    if not s:
        return False
    # Preserve genuine locality/street names like "Mandir Marg", "Hospital Road", "School Lane".
    if _LOCALITY_CONTEXT_RE.search(s):
        return False
    return bool(_NON_LOCALITY_POI_RE.search(s))


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin(math.radians(lat2 - lat1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


def _point(rec: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    try:
        lat, lon = float(rec.get("latitude") or 0), float(rec.get("longitude") or 0)
    except (TypeError, ValueError):
        return None
    return (lat, lon) if lat and lon else None


def _polygon(rec: Dict[str, Any]):
    geom = rec.get("geometry")
    if not geom and rec.get("geojson"):
        try:
            geom = json.loads(rec["geojson"]) if isinstance(rec["geojson"], str) else rec["geojson"]
        except Exception:
            geom = None
    if not isinstance(geom, dict) or geom.get("type") not in ("Polygon", "MultiPolygon"):
        return None
    try:
        from shapely.geometry import shape
        g = shape(geom)
        if not g.is_valid:
            g = g.buffer(0)
        return None if g.is_empty else g
    except Exception:
        return None


def _approx_km2(geom, lat: float) -> float:
    """Polygon area in km² (equirectangular approximation, fine for a size cut-off)."""
    return geom.area * (111.32 ** 2) * math.cos(math.radians(lat))


def _is_osm(rec: Dict[str, Any]) -> bool:
    return bool(rec.get("osm_id")) or str(rec.get("source") or "").lower().startswith("openstreetmap")


def _can_be_parent(rec: Dict[str, Any], district_keys: Optional[Set[str]] = None, city: str = "") -> bool:
    st = str(rec.get("settlement_type") or "").lower()
    if not _is_osm(rec) or st in _NON_PARENT_TYPES or type_class(rec) != "locality":
        return False
    name = str(rec.get("name") or "").strip()
    if is_gibberish_area_name(name) or is_non_locality_poi_name(name):
        return False
    nk = name_key(name, city)
    raw_low = re.sub(r"\s+", " ", name.lower()).strip()
    if raw_low in _EXCLUDED_DISTRICT_PARENT_KEYS or raw_low.endswith((" district", " division")):
        return False
    if district_keys and (nk in district_keys or raw_low in district_keys):
        return False
    return True


def _label(rec: Dict[str, Any]) -> str:
    sid = source_id(rec)
    return f"{rec.get('name', '')} ({sid})" if sid else str(rec.get("name", ""))


def apply_district_authority(records: List[Dict[str, Any]], state_code_hint: str = "") -> int:
    """Sets district from the verified district boundaries. Returns how many were set."""
    from utils.area_explorer import load_state_districts, normalize_state_code
    from shapely.geometry import Point, shape
    from shapely.strtree import STRtree

    by_state: Dict[str, Any] = {}
    changed = 0
    for r in records:
        p = _point(r)
        sc = normalize_state_code(r.get("state_code") or state_code_hint)[0]
        if not p or not sc:
            continue
        if sc not in by_state:
            polys, meta = [], []
            for dname, info in load_state_districts(sc).items():
                try:
                    g = shape(info["polygon_geom"])
                    g = g if g.is_valid else g.buffer(0)
                    polys.append(g)
                    meta.append((dname, info.get("source_label", "OSM district boundary")))
                except Exception:
                    continue
            by_state[sc] = (STRtree(polys), polys, meta) if polys else None
        idx = by_state[sc]
        if not idx:
            continue
        tree, polys, meta = idx
        pt = Point(p[1], p[0])
        for i in tree.query(pt):
            if polys[i].covers(pt):
                dname, label = meta[int(i)]
                if r.get("district") != dname or not r.get("district_source"):
                    changed += 1
                r["district"] = dname
                r["district_source"] = label
                break
    return changed


def resolve_parent_areas(records: List[Dict[str, Any]], city: str = "") -> Dict[str, int]:
    """
    Sets parent_area / parent_source / parent_confidence on every record (in place).
    Returns counts per outcome.
    """
    from shapely.geometry import Point
    from shapely.strtree import STRtree
    from shapely.ops import nearest_points

    # Collect known district names from the dataset so district polygons are never used as parents
    district_keys: Set[str] = set()
    for r in records:
        d = str(r.get("district") or "").strip()
        if d:
            district_keys.add(name_key(d, city))
            district_keys.add(re.sub(r"\s+", " ", d.lower()).strip())

    # Candidate parents from OSM records in this result set
    poly_recs, polys, pt_recs = [], [], []
    for r in records:
        if not _can_be_parent(r, district_keys=district_keys, city=city):
            continue
        g = _polygon(r)
        p = _point(r)
        if g is not None:
            lat = p[0] if p else g.centroid.y
            if _approx_km2(g, lat) <= MAX_PARENT_AREA_KM2:
                poly_recs.append(r)
                polys.append(g)
        elif p:
            pt_recs.append(r)
    tree = STRtree(polys) if polys else None
    pt_geoms = [Point(r["longitude"], r["latitude"]) for r in pt_recs]
    pt_tree = STRtree(pt_geoms) if pt_geoms else None
    keys = {id(r): name_key(r.get("name", ""), city) for r in records}

    counts = {"containment": 0, "source": 0, "nearest": 0, "not_found": 0}
    deg_radius = NEAREST_LOCALITY_MAX_M / 111_320.0 * 1.5     # generous search box in degrees

    for r in records:
        p = _point(r)
        own_poly = _polygon(r)
        own_key = keys[id(r)]

        def eligible(cand: Dict[str, Any], cand_geom=None) -> bool:
            if cand is r or keys[id(cand)] == own_key:
                return False
            if own_poly is not None and cand_geom is not None and cand_geom.area <= own_poly.area:
                return False
            return True

        # 1. Smallest containing OSM locality polygon
        best = None
        if tree is not None and p:
            pt = Point(p[1], p[0])
            for i in tree.query(pt):
                i = int(i)
                g = polys[i]
                if g.covers(pt) and eligible(poly_recs[i], g):
                    if best is None or g.area < polys[best].area:
                        best = i
        if best is not None:
            r["parent_area"] = poly_recs[best].get("name", "")
            r["parent_source"] = f"OSM polygon containment: {_label(poly_recs[best])}"
            r["parent_confidence"] = CONF_HIGH
            counts["containment"] += 1
            continue

        # 2. Parent supplied by the record's own source
        if str(r.get("parent_area") or "").strip():
            if not r.get("parent_source"):
                r["parent_source"] = "Source record (origin not recorded)"
            r["parent_confidence"] = CONF_LOW
            counts["source"] += 1
            continue

        # 3. Nearest OSM locality within NEAREST_LOCALITY_MAX_M
        nearest: Optional[Tuple[float, Dict[str, Any]]] = None
        if p:
            pt = Point(p[1], p[0])
            box = pt.buffer(deg_radius)
            if tree is not None:
                for i in tree.query(box):
                    i = int(i)
                    if not eligible(poly_recs[i], polys[i]):
                        continue
                    edge = nearest_points(polys[i].boundary, pt)[0]
                    d = _haversine_m(p[0], p[1], edge.y, edge.x)
                    if nearest is None or d < nearest[0]:
                        nearest = (d, poly_recs[i])
            if pt_tree is not None:
                for i in pt_tree.query(box):
                    i = int(i)
                    cand = pt_recs[i]
                    if not eligible(cand):
                        continue
                    d = _haversine_m(p[0], p[1], float(cand["latitude"]), float(cand["longitude"]))
                    if nearest is None or d < nearest[0]:
                        nearest = (d, cand)
        if nearest and nearest[0] <= NEAREST_LOCALITY_MAX_M:
            d, cand = nearest
            r["parent_area"] = cand.get("name", "")
            r["parent_source"] = f"Nearest OSM locality ({int(round(d))} m): {_label(cand)}"
            r["parent_confidence"] = CONF_LOW
            counts["nearest"] += 1
            continue

        # 4. Nothing: leave blank
        r["parent_area"] = ""
        r["parent_source"] = ""
        r["parent_confidence"] = CONF_NOT_FOUND
        counts["not_found"] += 1
    return counts


def resolve_localities(records: List[Dict[str, Any]], city: str = "", state_code_hint: str = "",
                       log: Optional[Callable[[str, str], None]] = None) -> List[Dict[str, Any]]:
    """District authority + Parent Area resolution, in place. Returns the same list."""
    if not records:
        return records
    d = apply_district_authority(records, state_code_hint)
    c = resolve_parent_areas(records, city)
    if log:
        log(f"[LOCALITY] District from boundaries: {d} | Parent Area: {c['containment']} by OSM polygon (HIGH), "
            f"{c['source']} from source data (LOW), {c['nearest']} nearest locality (LOW), "
            f"{c['not_found']} not found.", "info")
    return records
