"""
area_dedup.py
-------------
Evidence-based duplicate handling for Area Explorer results (Phase 1: A1-A3).

Rules
- A name key (A1) only *proposes* a match. Two records are merged only when the names
  match AND there is location evidence (A2):
    * one record's point lies inside the other's polygon, or
    * both polygons overlap by >= 50% of the smaller one (two polygons are never merged
      on distance alone), or
    * one polygon and one point just outside it (<= 200 m from its edge), compatible types, or
    * two points within a type-specific distance, the types are compatible and
      the known districts agree.
- Records with the same name that fail these rules are kept as separate places.
- Near misses are never merged; they are flagged as "Possible Duplicate" (A3).
- Records carrying the same OSM ID or Google place ID are one place by identity and are
  merged first (rule "same_source_id"), whatever their names.
- Every merge is recorded in an audit trail that travels with the kept record (A3).
- The kept record keeps its own source ID and geometry; nothing is filled in from
  the merged record (no fabricated values).

Records are the plain dicts used by Area Explorer (AreaRecord.to_dict() or the
normalized Google Maps dicts).
"""

from __future__ import annotations

import json
import math
import re
import time
import unicodedata
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

# ─────────────────────────────────────────────────────────────
#  A1 — NAME KEY
# ─────────────────────────────────────────────────────────────

_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6",
          "vii": "7", "viii": "8", "ix": "9", "x": "10"}
# Words after which a multi-letter roman numeral is a number ("Phase III", "GK II")
_NUMBERED_WORDS = {"part", "pt", "phase", "sector", "sec", "extension", "stage",
                   "kailash", "gk", "vihar", "enclave", "nagar"}
# Single letters (I, V, X) are numbers only after these; "Block X" stays a letter
_SINGLE_ROMAN_WORDS = {"part", "pt", "phase", "stage", "extension"}
_ABBREVIATIONS = {
    "extn": "extension", "ext": "extension", "apts": "apartments", "apt": "apartments",
    "aptt": "apartments", "apartment": "apartments", "appartment": "apartments",
    "appartments": "apartments", "apartmment": "apartments", "soc": "society",
    "ngr": "nagar", "encl": "enclave", "sec": "sector", "pkt": "pocket", "ph": "phase",
    "mkt": "market", "bazar": "bazaar", "colny": "colony", "cly": "colony",
}
# Multi-word spellings of one locality, applied to the joined key
_PHRASE_ALIASES = [
    (r"\br\s*k\s+puram\b", "rk puram"),
    (r"\brama\s*krishna\s+puram\b", "rk puram"),
    (r"\bramakrishna\s+puram\b", "rk puram"),
    (r"\bi\s*p\s+extension\b", "ip extension"),
    (r"\bgreater\s+kailash\b", "gk"),
]
_CITY_SUFFIXES = ("new delhi", "delhi")


def _fold_spelling(token: str) -> str:
    """Folds common Hindi-to-English spelling variants: Mahaveer/Mahavir, Shree/Shri."""
    if not token.isalpha() or len(token) <= 3:
        return token
    t = token
    t = t.replace("ee", "i").replace("oo", "u").replace("aa", "a")
    t = t.replace("w", "v")
    t = re.sub(r"(.)\1+", r"\1", t)          # doubled letters: "Chattarpur" -> "Chatarpur"
    return t


def name_key(name: str, city: str = "") -> str:
    """
    Comparison key for an area name. Equal keys mean "possibly the same name";
    they never mean "the same place" on their own.
    """
    n = unicodedata.normalize("NFKC", str(name or "")).lower()
    n = n.replace("’", "").replace("'", "")
    n = re.sub(r"[^\w\s]", " ", n)
    n = re.sub(r"_", " ", n)
    n = re.sub(r"\s+", " ", n).strip()

    # Trailing city: "ashok nagar delhi" -> "ashok nagar" (keep "south delhi" style districts)
    city_l = str(city or "").split(",")[0].strip().lower()
    for suffix in sorted({city_l, *_CITY_SUFFIXES} - {""}, key=len, reverse=True):
        if n.endswith(" " + suffix):
            before = n[: -len(suffix) - 1].split()
            if before and before[-1] not in {"south", "north", "east", "west", "central", "outer", "old", "new"}:
                n = " ".join(before)
            break

    tokens = n.split()
    out: List[str] = []
    for i, tok in enumerate(tokens):
        tok = _ABBREVIATIONS.get(tok, tok)
        prev = out[-1] if out else ""
        if tok in _ROMAN:
            if len(tok) == 1:
                if prev in _SINGLE_ROMAN_WORDS:
                    tok = _ROMAN[tok]
            elif prev in _NUMBERED_WORDS or i == len(tokens) - 1:
                tok = _ROMAN[tok]
        out.append(tok)
    # "part 2" / "pt 2" -> "2"
    joined = " ".join(out)
    joined = re.sub(r"\b(?:part|pt)\s+(?=\d)", "", joined)
    for pat, rep in _PHRASE_ALIASES:
        joined = re.sub(pat, rep, joined)
    return " ".join(_fold_spelling(t) for t in joined.split())


# ─────────────────────────────────────────────────────────────
#  A2 — MERGE EVIDENCE
# ─────────────────────────────────────────────────────────────

# Type class -> maximum point-to-point distance (metres) for a merge
MERGE_DISTANCE_M = {
    "society": 150.0,
    "market": 300.0,
    "unit": 300.0,        # block / pocket / sector / phase
    "industrial": 1000.0,
    "locality": 1000.0,
}
POSSIBLE_DUPLICATE_FACTOR = 2.0      # same key but up to 2x the merge distance -> flag only
SIMILAR_NAME_RATIO = 0.88            # different keys this similar within merge distance -> flag only
POLYGON_OVERLAP_MIN = 0.5
POLYGON_EDGE_TOLERANCE_M = 200.0     # a point this close outside a same-name outline is the same place


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def type_class(rec: Dict[str, Any]) -> str:
    """Coarse type used for compatibility and distance limits."""
    t = f"{rec.get('settlement_type', '')} {rec.get('display_type', '')} {rec.get('type', '')}".lower()
    if re.search(r"society|apartment|housing|cghs|residency", t):
        return "society"
    if re.search(r"market|mandi|bazaar|commercial", t):
        return "market"
    if re.search(r"\b(block|pocket|sector|phase)\b", t):
        return "unit"
    if "industrial" in t:
        return "industrial"
    return "locality"


def types_compatible(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    ca, cb = type_class(a), type_class(b)
    if ca == cb:
        return True
    # A generic OSM "Named Area" can be anything
    generic = {"named_area", "named area", ""}
    ta = str(a.get("settlement_type") or "").lower()
    tb = str(b.get("settlement_type") or "").lower()
    return ta in generic or tb in generic


def _geometry(rec: Dict[str, Any]):
    """Shapely polygon for a record, or None."""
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
        return g if not g.is_empty else None
    except Exception:
        return None


def _point(rec: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    try:
        lat = float(rec.get("latitude") or 0.0)
        lon = float(rec.get("longitude") or 0.0)
    except (TypeError, ValueError):
        return None
    if not lat or not lon:
        return None
    return lat, lon


def source_id(rec: Dict[str, Any]) -> str:
    """The record's original source identifier (OSM id, Google place id, or its Maps URL)."""
    if rec.get("osm_id"):
        return f"osm:{rec['osm_id']}"
    url = str(rec.get("google_maps_url") or rec.get("maps_url") or "")
    m = re.search(r"!19s(ChIJ[\w-]+)", url)
    if m:
        return f"gmaps:{m.group(1)}"
    m = re.search(r"!1s(0x[0-9a-f]+:0x[0-9a-f]+)", url, re.I)
    if m:
        return f"gmaps:{m.group(1)}"
    return url or ""


_UNSET = object()


def merge_evidence(a: Dict[str, Any], b: Dict[str, Any],
                   ga: Any = _UNSET, gb: Any = _UNSET) -> Tuple[Optional[str], Optional[float]]:
    """
    Returns (rule, distance_m) when a and b are the same place, else (None, distance_m).
    Callers must already have checked that the name keys match. ga / gb are optional
    pre-parsed geometries (None = no polygon).
    """
    pa, pb = _point(a), _point(b)
    dist = _haversine_m(pa[0], pa[1], pb[0], pb[1]) if (pa and pb) else None
    if ga is _UNSET:
        ga = _geometry(a)
    if gb is _UNSET:
        gb = _geometry(b)

    if ga is not None or gb is not None:
        try:
            from shapely.geometry import Point
            if ga is not None and pb and ga.covers(Point(pb[1], pb[0])):
                return "point_in_polygon", dist
            if gb is not None and pa and gb.covers(Point(pa[1], pa[0])):
                return "point_in_polygon", dist
            if ga is not None and gb is not None:
                inter = ga.intersection(gb).area
                smaller = min(ga.area, gb.area)
                if smaller > 0 and inter / smaller >= POLYGON_OVERLAP_MIN:
                    return "polygon_overlap", dist
                # Two outlines that neither contain each other nor overlap enough are
                # different areas, however close their centres are.
                return None, dist
            # One outline, one point outside it: only an imprecise pin right at the edge counts
            poly, pt = (ga, pb) if ga is not None else (gb, pa)
            if pt and types_compatible(a, b):
                from shapely.ops import nearest_points
                edge_pt = nearest_points(poly.boundary, Point(pt[1], pt[0]))[0]
                edge_m = _haversine_m(pt[0], pt[1], edge_pt.y, edge_pt.x)
                if edge_m <= POLYGON_EDGE_TOLERANCE_M:
                    return f"near_polygon_edge_{int(POLYGON_EDGE_TOLERANCE_M)}m", dist
            return None, dist
        except Exception:
            return None, dist

    if dist is None or not types_compatible(a, b):
        return None, dist
    da = str(a.get("district") or "").strip().lower()
    db = str(b.get("district") or "").strip().lower()
    if da and db and da != db:
        return None, dist
    limit = min(MERGE_DISTANCE_M[type_class(a)], MERGE_DISTANCE_M[type_class(b)])
    if dist <= limit:
        return f"within_{int(limit)}m", dist
    return None, dist


# ─────────────────────────────────────────────────────────────
#  DEDUP + AUDIT (A2, A3)
# ─────────────────────────────────────────────────────────────

def _priority(rec: Dict[str, Any], index: int, geom: Any) -> Tuple[int, int, int]:
    """Lower sorts first: polygons, then OpenStreetMap, then original order."""
    has_poly = 0 if geom is not None else 1
    is_osm = 0 if str(rec.get("source") or "").lower().startswith("openstreetmap") or rec.get("osm_id") else 1
    return has_poly, is_osm, index


def _uid(rec: Dict[str, Any]) -> str:
    from utils.area_identity import unique_id
    return rec.get("unique_id") or unique_id(rec)


def _describe(rec: Dict[str, Any], dist: Optional[float]) -> str:
    uid = _uid(rec) or source_id(rec) or "no ID"
    d = f", {int(round(dist))} m" if dist is not None else ""
    return f"{rec.get('name', '')} ({uid}{d})"


def dedupe_records(
    records: List[Dict[str, Any]],
    city: str = "",
    flag_possible: bool = True,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Merges records that are proven to be the same place and flags near misses.

    Returns (kept_records, audit_rows). Kept records are the original dicts (same objects,
    original order) with these fields added or extended:
      also_known_as       "; "-joined names of merged records that were spelled differently
      possible_duplicate  "; "-joined descriptions of near misses (never merged)
      merged_source_ids   "; "-joined source IDs of merged records
      merge_audit         list of audit dicts for merges into this record
    """
    n = len(records)
    keys = [name_key(r.get("name", ""), city) for r in records]
    groups: Dict[str, List[int]] = {}
    for i, k in enumerate(keys):
        if k:
            groups.setdefault(k, []).append(i)

    merged_into: Dict[int, int] = {}
    audit_rows: List[Dict[str, Any]] = []
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    geoms: Dict[int, Any] = {}

    def geom_of(j: int):
        if j not in geoms:
            geoms[j] = _geometry(records[j])
        return geoms[j]

    def record_merge(r_i: int, i: int, rule: str, dist: Optional[float], key: str) -> None:
        merged_into[i] = r_i
        kept, gone = records[r_i], records[i]
        row = {
            "Kept Name": kept.get("name", ""),
            "Kept Source": kept.get("source", ""),
            "Kept Source ID": source_id(kept),
            "Kept Unique ID": _uid(kept),
            "Merged Name": gone.get("name", ""),
            "Merged Source": gone.get("source", ""),
            "Merged Source ID": source_id(gone),
            "Merged Unique ID": _uid(gone),
            "Merged Latitude": gone.get("latitude", ""),
            "Merged Longitude": gone.get("longitude", ""),
            "Distance (m)": round(dist, 1) if dist is not None else "",
            "Rule": rule,
            "Name Key": key,
            "Merged At": now,
        }
        audit_rows.append(row)
        kept.setdefault("merge_audit", []).append(row)
        ids = [s for s in str(kept.get("merged_source_ids") or "").split("; ") if s]
        sid = source_id(gone)
        if sid and sid not in ids:
            ids.append(sid)
        kept["merged_source_ids"] = "; ".join(ids)
        if str(gone.get("name", "")).strip() and gone.get("name", "").strip().lower() != str(kept.get("name", "")).strip().lower():
            akas = [s for s in str(kept.get("also_known_as") or "").split("; ") if s]
            if gone["name"].strip() not in akas:
                akas.append(gone["name"].strip())
            kept["also_known_as"] = "; ".join(akas)

    # Identity first: the same OSM object or Google place reported twice is one place,
    # whatever names the two copies carry.
    by_sid: Dict[str, List[int]] = {}
    for i, r in enumerate(records):
        sid = source_id(r)
        if sid.startswith("osm:") or sid.startswith("gmaps:"):
            by_sid.setdefault(sid, []).append(i)
    for sid, idxs in by_sid.items():
        if len(idxs) < 2:
            continue
        ordered = sorted(idxs, key=lambda j: _priority(records[j], j, geom_of(j)))
        for i in ordered[1:]:
            pa, pb = _point(records[ordered[0]]), _point(records[i])
            dist = _haversine_m(pa[0], pa[1], pb[0], pb[1]) if (pa and pb) else None
            record_merge(ordered[0], i, "same_source_id", dist, keys[i])

    for key, idxs in groups.items():
        idxs = [i for i in idxs if i not in merged_into]
        if len(idxs) < 2:
            continue
        reps: List[int] = []
        for i in sorted(idxs, key=lambda j: _priority(records[j], j, geom_of(j))):
            target = None
            for r_i in reps:
                rule, dist = merge_evidence(records[r_i], records[i], geom_of(r_i), geom_of(i))
                if rule:
                    target = (r_i, rule, dist)
                    break
            if target is None:
                reps.append(i)
                continue
            r_i, rule, dist = target
            record_merge(r_i, i, rule, dist, key)

    kept_idx = [i for i in range(n) if i not in merged_into]
    kept_records = [records[i] for i in kept_idx]
    for r in kept_records:
        r.setdefault("also_known_as", r.get("also_known_as") or "")
        r.setdefault("merged_source_ids", r.get("merged_source_ids") or "")
        r.setdefault("possible_duplicate", r.get("possible_duplicate") or "")

    if flag_possible:
        _flag_possible_duplicates(kept_records, [keys[i] for i in kept_idx])
    return kept_records, audit_rows


def _add_flag(rec: Dict[str, Any], text: str) -> None:
    flags = [s for s in str(rec.get("possible_duplicate") or "").split("; ") if s]
    if text not in flags:
        flags.append(text)
    rec["possible_duplicate"] = "; ".join(flags)


def _flag_possible_duplicates(recs: List[Dict[str, Any]], keys: List[str]) -> None:
    """
    Near misses among kept records (never merged):
      - same name key, compatible types, beyond the merge distance but within 2x of it;
      - different but very similar keys within the merge distance.
    Uses a ~2 km grid so only nearby records are compared.
    """
    cell = 0.02
    grid: Dict[Tuple[int, int], List[int]] = {}
    pts: List[Optional[Tuple[float, float]]] = []
    for i, r in enumerate(recs):
        p = _point(r)
        pts.append(p)
        if p:
            grid.setdefault((int(p[0] // cell), int(p[1] // cell)), []).append(i)

    seen_pairs = set()
    for (cx, cy), members in grid.items():
        neighbours: List[int] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                neighbours.extend(grid.get((cx + dx, cy + dy), []))
        for i in members:
            for j in neighbours:
                if j <= i or (i, j) in seen_pairs:
                    continue
                seen_pairs.add((i, j))
                a, b = recs[i], recs[j]
                if not types_compatible(a, b):
                    continue
                d = _haversine_m(pts[i][0], pts[i][1], pts[j][0], pts[j][1])
                limit = min(MERGE_DISTANCE_M[type_class(a)], MERGE_DISTANCE_M[type_class(b)])
                flag = False
                if keys[i] and keys[i] == keys[j]:
                    flag = d <= limit * POSSIBLE_DUPLICATE_FACTOR
                elif keys[i] and keys[j] and d <= limit:
                    flag = SequenceMatcher(None, keys[i], keys[j]).ratio() >= SIMILAR_NAME_RATIO
                if flag:
                    _add_flag(a, "Possible duplicate of " + _describe(b, d))
                    _add_flag(b, "Possible duplicate of " + _describe(a, d))


def collect_audit(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """All merge audit rows carried by a list of kept records."""
    rows: List[Dict[str, Any]] = []
    for r in records:
        rows.extend(r.get("merge_audit") or [])
    return rows
