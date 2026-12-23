"""
gis_validator.py
----------------
Validation of a staged run before it may be marked VALIDATED (GIS P2: administrative units).

Every finding is written to quality_issues (in the staging database, so it travels with the
run) and summarised in the returned report. ERROR findings block the run; WARNING and INFO
findings are recorded and reported but do not block it. Nothing is repaired or invented here.

Administrative unit checks
  attributes   name present; level known; state code present and as expected
  geometry     required levels have a geometry; valid (no silent repair); polygonal; inside
               the India bounding box; area not suspiciously small
  hierarchy    parent exists in the run; parent level is above the child; child lies inside
               its parent's geometry and inside the reference outline; units of one level
               cover the reference outline; units of one level do not overlap
  names        names compared with an official reference list (normalised with the
               Area Explorer name key)
  duplicates   gis_deduplication (same source ID; same name and overlapping; same geometry)
Areas are geodesic (WGS84 ellipsoid).
"""

from __future__ import annotations

import json
import sqlite3
from itertools import combinations
from typing import Any, Dict, Iterable, List, Optional

from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from utils.area_dedup import name_key
from utils.gis import gis_deduplication as dedup
from utils.gis.coordinate_transformer import geodesic_area_m2
from utils.gis.geometry_handler import from_wkb, validate
from utils.gis.gis_repository import add_quality_issue

LEVEL_RANK = {"country": 0, "state": 1, "union_territory": 1, "district": 2, "sub_district": 3,
              "block": 3, "municipality": 3, "town": 4, "village": 4, "ward": 5, "other": 9}
INDIA_BBOX = (68.0, 6.0, 97.5, 37.6)   # minx, miny, maxx, maxy (same box as the PIN directory)

DEFAULT_ADMIN_RULES: Dict[str, Any] = {
    "geometry_required_levels": ["district", "sub_district", "block", "village", "town",
                                 "municipality", "ward"],
    "min_area_km2": 0.01,
    "inside_reference_error_below": 0.95,      # share of a unit's area inside the reference outline
    "inside_reference_warning_below": 0.99,
    "inside_parent_error_below": 0.95,
    "coverage_warning_below": 0.95,            # share of the reference outline covered by one level
    "overlap_error_above": 0.01,               # overlap / smaller unit's area
    "overlap_warning_above": 0.001,
}


def _km2(geom: Optional[BaseGeometry]) -> float:
    return geodesic_area_m2(geom) / 1e6 if geom is not None and not geom.is_empty else 0.0


class _Collector:
    def __init__(self, conn: sqlite3.Connection, run_id: int):
        self.conn, self.run_id = conn, run_id
        self.findings: List[Dict[str, Any]] = []

    def add(self, severity: str, rule: str, feature_id: Optional[str] = None, **detail: Any) -> None:
        add_quality_issue(self.conn, self.run_id, severity, rule, "admin_units" if feature_id else None,
                          feature_id, detail)
        self.findings.append({"severity": severity, "rule": rule, "feature_id": feature_id, "detail": detail})


def validate_admin_run(conn: sqlite3.Connection, run_id: int, *, expected_state_code: Optional[str] = None,
                       reference_outline: Optional[BaseGeometry] = None,
                       reference_names: Optional[Dict[str, Iterable[str]]] = None,
                       external_parents: Optional[Dict[str, Dict[str, Any]]] = None,
                       rules: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Validates the admin_units of a staged run. Writes quality_issues; returns the report.

    reference_names: {level: [official names]} - compared, never used to add or rename units.
    external_parents: {feature_id: {"level", "geom"}} - ACTIVE admin units of other runs that
    units of this run may name as parent (e.g. a municipal body under the state).
    """
    r = dict(DEFAULT_ADMIN_RULES, **(rules or {}))
    out = _Collector(conn, run_id)
    rows = [dict(x) for x in conn.execute("SELECT * FROM admin_units WHERE run_id = ? ORDER BY fid", (run_id,))]
    units: List[Dict[str, Any]] = []
    for row in rows:
        geom = from_wkb(row["geom_wkb"]) if row["geom_wkb"] is not None else None
        units.append({**row, "geom": geom})
    by_id = {u["feature_id"]: u for u in units}

    if not units:
        out.add("ERROR", "no_admin_units")

    # ── attributes and geometry ──
    for u in units:
        fid = u["feature_id"]
        if not (u.get("name") or "").strip():
            out.add("ERROR", "name_missing", fid)
        if u["level"] not in LEVEL_RANK:
            out.add("ERROR", "level_unknown", fid, level=u["level"])
        if expected_state_code and u.get("state_code") != expected_state_code:
            out.add("ERROR", "state_code_mismatch", fid, expected=expected_state_code, found=u.get("state_code"))
        g = u["geom"]
        if g is None:
            if u["level"] in r["geometry_required_levels"]:
                out.add("ERROR", "geometry_missing", fid, level=u["level"])
            else:
                out.add("INFO", "geometry_not_imported", fid, level=u["level"])
            continue
        ok, reason = validate(g)
        if not ok:
            out.add("ERROR", "geometry_invalid", fid, reason=reason)
        if g.geom_type not in ("Polygon", "MultiPolygon"):
            out.add("ERROR", "geometry_not_polygonal", fid, geom_type=g.geom_type)
        minx, miny, maxx, maxy = g.bounds
        if minx < INDIA_BBOX[0] or miny < INDIA_BBOX[1] or maxx > INDIA_BBOX[2] or maxy > INDIA_BBOX[3]:
            out.add("ERROR", "outside_india_bbox", fid, bounds=[minx, miny, maxx, maxy])
        area = _km2(g)
        u["area_calc_km2"] = area
        if area < r["min_area_km2"]:
            out.add("WARNING", "area_very_small", fid, area_km2=round(area, 6))

    polys = [u for u in units if u["geom"] is not None and u["geom"].geom_type in ("Polygon", "MultiPolygon")
             and u["geom"].is_valid]
    poly_ids = {id(u) for u in polys}

    # ── hierarchy ──
    for u in units:
        pid = u.get("parent_feature_id")
        if not pid:
            if LEVEL_RANK.get(u["level"], 9) > 1:
                out.add("INFO", "parent_not_set", u["feature_id"], level=u["level"])
            continue
        parent = by_id.get(pid)
        external = False
        if parent is None and pid in (external_parents or {}):
            parent, external = external_parents[pid], True
        if parent is None:
            out.add("ERROR", "parent_not_in_run", u["feature_id"], parent_feature_id=pid)
            continue
        if LEVEL_RANK.get(parent["level"], 9) >= LEVEL_RANK.get(u["level"], 9):
            out.add("ERROR", "parent_level_not_above_child", u["feature_id"],
                    child_level=u["level"], parent_level=parent["level"])
        pgeom = parent.get("geom")
        parent_ok = (pgeom is not None and pgeom.geom_type in ("Polygon", "MultiPolygon") and pgeom.is_valid) \
            if external else id(parent) in poly_ids
        if id(u) in poly_ids and parent_ok:
            share = _km2(u["geom"].intersection(pgeom)) / max(_km2(u["geom"]), 1e-12)
            if share < r["inside_parent_error_below"]:
                out.add("ERROR", "outside_parent", u["feature_id"], share_inside=round(share, 4))

    checks: Dict[str, Any] = {}
    if reference_outline is not None:
        ref_area = _km2(reference_outline)
        checks["reference_area_km2"] = round(ref_area, 3)
        for u in polys:
            share = _km2(u["geom"].intersection(reference_outline)) / max(_km2(u["geom"]), 1e-12)
            u["share_inside_reference"] = share
            if share < r["inside_reference_error_below"]:
                out.add("ERROR", "outside_reference_outline", u["feature_id"], share_inside=round(share, 4))
            elif share < r["inside_reference_warning_below"]:
                out.add("WARNING", "partly_outside_reference_outline", u["feature_id"], share_inside=round(share, 4))
        for level in sorted({u["level"] for u in polys}):
            same = [u["geom"] for u in polys if u["level"] == level]
            covered = _km2(unary_union(same).intersection(reference_outline)) / max(ref_area, 1e-12)
            checks[f"coverage_of_reference_{level}"] = round(covered, 5)
            if covered < r["coverage_warning_below"]:
                out.add("WARNING", "incomplete_coverage", None, level=level, coverage=round(covered, 4))

    # ── overlaps between units of the same level ──
    max_overlap = 0.0
    for a, b in combinations(polys, 2):
        if a["level"] != b["level"] or not a["geom"].intersects(b["geom"]):
            continue
        inter = a["geom"].intersection(b["geom"])
        if inter.is_empty or inter.area == 0:
            continue
        ratio = _km2(inter) / max(min(_km2(a["geom"]), _km2(b["geom"])), 1e-12)
        max_overlap = max(max_overlap, ratio)
        if ratio > r["overlap_error_above"]:
            out.add("ERROR", "units_overlap", a["feature_id"], other=b["feature_id"], overlap=round(ratio, 5))
        elif ratio > r["overlap_warning_above"]:
            out.add("WARNING", "units_overlap_slightly", a["feature_id"], other=b["feature_id"],
                    overlap=round(ratio, 6))
    checks["max_pairwise_overlap"] = round(max_overlap, 6)

    # ── official name list ──
    for level, names in (reference_names or {}).items():
        official = {name_key(n): n for n in names}
        found = {name_key(u["name"] or ""): u for u in units if u["level"] == level}
        missing = sorted(official[k] for k in set(official) - set(found))
        extra = sorted(found[k]["name"] for k in set(found) - set(official))
        checks[f"reference_names_{level}"] = {"official": len(official), "found": len(found),
                                              "missing": missing, "not_in_reference": extra}
        for n in missing:
            out.add("WARNING", "official_name_missing", None, level=level, name=n)
        for n in extra:
            out.add("WARNING", "name_not_in_official_list", found[name_key(n)]["feature_id"], level=level, name=n)

    # ── duplicates ──
    for f in dedup.find_duplicates(units):
        out.add(f["severity"], "duplicate_" + f["kind"].lower(), f["a"], other=f["b"], **f["detail"])

    counts = {s: sum(1 for f in out.findings if f["severity"] == s) for s in ("ERROR", "WARNING", "INFO")}
    levels: Dict[str, int] = {}
    for u in units:
        levels[u["level"]] = levels.get(u["level"], 0) + 1
    return {
        "passed": counts["ERROR"] == 0,
        "counts": counts,
        "units": len(units),
        "units_by_level": levels,
        "checks": checks,
        "rules": r,
        "findings": out.findings,
        "unit_summary": [{"feature_id": u["feature_id"], "name": u["name"], "level": u["level"],
                          "parent_feature_id": u.get("parent_feature_id"),
                          "area_km2": round(u.get("area_calc_km2", 0.0), 3) if u["geom"] is not None else None,
                          "share_inside_reference": round(u["share_inside_reference"], 5)
                          if "share_inside_reference" in u else None} for u in units],
    }


DEFAULT_LOCALITY_RULES: Dict[str, Any] = {
    "district_share_note_below": 0.95,       # outline share inside its district below this -> INFO
    "max_parent_area_km2": 60.0,             # larger outlines are noted (never used as parents)
}


def validate_locality_run(conn: sqlite3.Connection, run_id: int, *, active_admin_ids: Iterable[str],
                          district_shares: Optional[Dict[str, Optional[float]]] = None,
                          rules: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Validates the localities and locality_relationships of a staged run.

    ERROR: no localities; missing name or geometry; outside India; district missing or not an
    active admin unit; a relationship pointing at nothing, at itself, or a WITHIN cycle;
    more than one WITHIN locality parent.
    WARNING: invalid geometry (stored unchanged, not used for containment).
    INFO: outline partly outside its district; outline too large to be a parent.
    """
    r = dict(DEFAULT_LOCALITY_RULES, **(rules or {}))
    out = _Collector(conn, run_id)
    admin_ids = set(active_admin_ids)
    locs = [dict(x) for x in conn.execute(
        "SELECT feature_id, name, geom_wkb, geom_valid, geom_kind, locality_type, admin_feature_id, minx, miny, "
        "maxx, maxy FROM localities WHERE run_id = ?", (run_id,))]
    ids = {x["feature_id"] for x in locs}
    if not locs:
        out.add("ERROR", "no_localities")
    by_type: Dict[str, int] = {}
    by_kind: Dict[str, int] = {}
    for x in locs:
        fid = x["feature_id"]
        by_type[x["locality_type"] or ""] = by_type.get(x["locality_type"] or "", 0) + 1
        by_kind[x["geom_kind"] or ""] = by_kind.get(x["geom_kind"] or "", 0) + 1
        if not (x["name"] or "").strip():
            out.add("ERROR", "name_missing", fid)
        if x["geom_wkb"] is None:
            out.add("ERROR", "geometry_missing", fid)
            continue
        if x["minx"] < INDIA_BBOX[0] or x["miny"] < INDIA_BBOX[1] or x["maxx"] > INDIA_BBOX[2] or x["maxy"] > INDIA_BBOX[3]:
            out.add("ERROR", "outside_india_bbox", fid)
        if not x["geom_valid"]:
            g = from_wkb(x["geom_wkb"])
            out.add("WARNING", "geometry_invalid_not_used_for_containment", fid, reason=validate(g)[1])
        elif x["geom_kind"] == "polygon" and _km2(from_wkb(x["geom_wkb"])) > r["max_parent_area_km2"]:
            out.add("INFO", "outline_too_large_to_be_parent", fid, area_km2=round(_km2(from_wkb(x["geom_wkb"])), 2))
        if not x["admin_feature_id"]:
            out.add("ERROR", "district_missing", fid)
        elif x["admin_feature_id"] not in admin_ids:
            out.add("ERROR", "district_not_active_admin_unit", fid, admin_feature_id=x["admin_feature_id"])
    for fid, share in (district_shares or {}).items():
        if share is not None and share < r["district_share_note_below"]:
            out.add("INFO", "outline_partly_outside_district", fid, share_inside=round(share, 4))

    rels = [dict(x) for x in conn.execute("SELECT * FROM locality_relationships WHERE run_id = ?", (run_id,))]
    stats: Dict[str, int] = {}
    within_parent: Dict[str, List[str]] = {}
    for rel in rels:
        key = f"{rel['relation']}/{rel['method']}/{rel['confidence']}" + (
            "/district" if rel["parent_table"] == "admin_units" else "")
        stats[key] = stats.get(key, 0) + 1
        child, parent = rel["child_feature_id"], rel["parent_feature_id"]
        if child == parent:
            out.add("ERROR", "relationship_to_itself", child)
        if child not in ids:
            out.add("ERROR", "relationship_child_unknown", child)
        target_ok = parent in admin_ids if rel["parent_table"] == "admin_units" else parent in ids
        if not target_ok:
            out.add("ERROR", "relationship_target_unknown", child, parent=parent, parent_table=rel["parent_table"])
        if rel["relation"] == "WITHIN" and rel["parent_table"] == "localities":
            within_parent.setdefault(child, []).append(parent)
    for child, parents in within_parent.items():
        if len(parents) > 1:
            out.add("ERROR", "several_within_parents", child, parents=parents)
    cycles = 0
    for start in within_parent:
        seen, cur = set(), start
        while cur in within_parent and cur not in seen:
            seen.add(cur)
            cur = within_parent[cur][0]
        if cur == start or (cur in seen and cur in within_parent):
            cycles += 1
            out.add("ERROR", "within_cycle", start)
    with_parent = {rel["child_feature_id"] for rel in rels if rel["parent_table"] == "localities"
                   and rel["relation"] in ("WITHIN", "ADJACENT")}
    counts = {s: sum(1 for f in out.findings if f["severity"] == s) for s in ("ERROR", "WARNING", "INFO")}
    return {
        "passed": counts["ERROR"] == 0,
        "counts": counts,
        "localities": len(locs),
        "by_type": dict(sorted(by_type.items())),
        "by_geometry": dict(sorted(by_kind.items())),
        "relationships": dict(sorted(stats.items())),
        "parent_locality_found": len(with_parent),
        "parent_locality_not_found": len(ids - with_parent),
        "within_cycles": cycles,
        "rules": r,
        "findings": out.findings,
    }


def report_json(report: Dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True, default=str)
