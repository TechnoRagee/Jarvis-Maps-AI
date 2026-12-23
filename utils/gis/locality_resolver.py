"""
locality_resolver.py (GIS)
--------------------------
GIS P3: locality geometry assembly and relationships, extending utils.locality_resolver.

Reused from the application's resolver (utils.locality_resolver): the nearest-locality
radius (NEAREST_LOCALITY_MAX_M = 1 km) and the largest outline that can be a parent locality
(MAX_PARENT_AREA_KM2 = 60 km²). Names are compared with utils.area_dedup.name_key.

Relationships produced (never invented; each names its method and confidence):
  locality  -> district   WITHIN   POLYGON_CONTAINMENT  HIGH   representative point inside the
                                                               district (active admin units)
  locality  -> locality   WITHIN   POLYGON_CONTAINMENT  HIGH   smallest valid locality outline
                                                               (<= 60 km², larger than the child,
                                                               different name) that holds the child's
                                                               point, and >= 90% of a child outline
  locality  -> locality   ADJACENT NEAREST              LOW    no containing outline: nearest locality
                                                               within 1 km (distance recorded)
  locality <-> locality   SAME_AS_CANDIDATE                    same normalised name and the point lies
                                                               in the outline / outlines overlap
                                                               (MEDIUM), or two points within 300 m
                                                               (LOW). Recorded only; never merged.
Difference from the application's Parent Area: types are not excluded by name pattern
(a sector or block outline can be the immediate container of a pocket); consumers that want
the app's "Parent Area" walk up the WITHIN chain.

Locality type comes from the OSM tags (place=* value, otherwise residential_area /
industrial_area from landuse=*), never from the name.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, polygonize, unary_union
from shapely.strtree import STRtree

from utils.area_dedup import name_key
from utils.locality_resolver import MAX_PARENT_AREA_KM2, NEAREST_LOCALITY_MAX_M
from utils.gis.coordinate_transformer import geodesic_area_m2, geodesic_distance_m

CHILD_SHARE_MIN = 0.90          # share of a child outline that must lie inside its parent
SAME_AS_POINT_M = 300.0         # two same-name points this close are a same-as candidate (LOW)
SAME_AS_IOU_MIN = 0.5
DISTRICT_SHARE_NOTE = 0.95      # a locality outline with less than this inside its district is noted


# ─────────────────────────────────────────────────────────────
#  GEOMETRY ASSEMBLY (Overpass "out geom")
# ─────────────────────────────────────────────────────────────

def _coords(geometry: List[Optional[Dict[str, float]]]) -> Optional[List[Tuple[float, float]]]:
    if not geometry or any(g is None for g in geometry):
        return None
    return [(float(g["lon"]), float(g["lat"])) for g in geometry]


def assemble_geometry(element: Dict[str, Any]):
    """(geometry or None, geom_kind or None, problem or ''). Nothing is guessed or repaired."""
    t = element.get("type")
    if t == "node":
        return Point(float(element["lon"]), float(element["lat"])), "point", ""
    if t == "way":
        pts = _coords(element.get("geometry"))
        if not pts or len(pts) < 2:
            return None, None, "way geometry missing or incomplete"
        if len(pts) >= 4 and pts[0] == pts[-1]:
            return Polygon(pts), "polygon", ""
        return LineString(pts), "line", ""
    if t == "relation":
        outer, inner = [], []
        for m in element.get("members", []):
            if m.get("type") != "way":
                continue
            pts = _coords(m.get("geometry"))
            if not pts or len(pts) < 2:
                return None, None, f"relation member way {m.get('ref')} has no complete geometry"
            (inner if m.get("role") == "inner" else outer if m.get("role") in ("outer", "") else []) \
                .append(LineString(pts))
        if not outer:
            return None, None, "relation has no outer ways"
        outer_polys = list(polygonize(unary_union(outer)))
        if not outer_polys:
            return None, None, "relation outer ways do not close into a ring"
        geom = unary_union(outer_polys)
        if inner:
            holes = list(polygonize(unary_union(inner)))
            if holes:
                geom = geom.difference(unary_union(holes))
        if geom.is_empty:
            return None, None, "relation geometry is empty"
        return geom, "polygon", ""
    return None, None, f"unsupported element type {t}"


def locality_type(tags: Dict[str, Any]) -> str:
    place = str(tags.get("place") or "").strip().lower()
    if place:
        return place
    landuse = str(tags.get("landuse") or "").strip().lower()
    if landuse:
        return f"{landuse}_area"
    if tags.get("boundary") == "administrative" and tags.get("admin_level"):
        return f"admin_boundary_level_{tags['admin_level']}"
    return "unknown"


_NAME_KEYS = (
    ("name", "primary"), ("official_name", "official"), ("alt_name", "alternate"), ("loc_name", "alternate"),
    ("old_name", "old"), ("short_name", "abbreviation"),
)


def names_from_tags(tags: Dict[str, Any]) -> List[Tuple[str, str, Optional[str]]]:
    """(name, name_type, lang) for every name tag; ';' lists split; exact duplicates dropped."""
    out: List[Tuple[str, str, Optional[str]]] = []
    seen = set()

    def add(value: str, ntype: str, lang: Optional[str]) -> None:
        for part in str(value).split(";"):
            part = part.strip()
            if part and (part, ntype, lang) not in seen:
                seen.add((part, ntype, lang))
                out.append((part, ntype, lang))

    for key, ntype in _NAME_KEYS:
        if tags.get(key):
            add(tags[key], ntype, None)
    primary = str(tags.get("name") or "").strip()
    for key, value in sorted(tags.items()):
        if ":" not in key:
            continue
        base, lang = key.split(":", 1)
        if base not in ("name", "alt_name", "old_name", "short_name", "official_name"):
            continue
        if base == "name" and lang == "en":
            if str(value).strip() != primary:
                add(value, "alternate", "en")
            continue
        ntype = "transliteration" if lang.lower().endswith("-latn") else (
            "vernacular" if base == "name" else dict(_NAME_KEYS)[base])
        add(value, ntype, lang)
    return out


# ─────────────────────────────────────────────────────────────
#  RELATIONSHIPS
# ─────────────────────────────────────────────────────────────

def _anchor(geom) -> Point:
    return geom if geom.geom_type == "Point" else geom.representative_point()


def _area_km2(geom) -> float:
    return geodesic_area_m2(geom) / 1e6 if geom.geom_type in ("Polygon", "MultiPolygon") else 0.0


def _edge_distance_m(geom, pt: Point) -> float:
    if geom.geom_type in ("Polygon", "MultiPolygon") and geom.covers(pt):
        return 0.0
    target = geom.boundary if geom.geom_type in ("Polygon", "MultiPolygon") else geom
    q = nearest_points(target, pt)[0]
    return geodesic_distance_m(pt.x, pt.y, q.x, q.y)


def resolve(localities: List[Dict[str, Any]], districts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """localities: feature_id, name, geom, valid. districts: feature_id, name, geom.

    Returns {"district": {fid: (district_fid, share)}, "relations": [...], "outside": [fid, ...]}.
    """
    d_geoms = [d["geom"] for d in districts]
    d_tree = STRtree(d_geoms) if d_geoms else None
    keys = {loc["feature_id"]: name_key(loc.get("name") or "") for loc in localities}
    anchors = {loc["feature_id"]: _anchor(loc["geom"]) for loc in localities}

    district_of: Dict[str, Tuple[str, Optional[float]]] = {}
    outside: List[str] = []
    for loc in localities:
        pt = anchors[loc["feature_id"]]
        hit = None
        if d_tree is not None:
            for i in d_tree.query(pt):
                if d_geoms[int(i)].covers(pt):
                    hit = districts[int(i)]
                    break
        if hit is None:
            outside.append(loc["feature_id"])
            continue
        share = None
        g = loc["geom"]
        if loc.get("valid") and g.geom_type in ("Polygon", "MultiPolygon"):
            share = _area_km2(g.intersection(hit["geom"])) / max(_area_km2(g), 1e-12)
        district_of[loc["feature_id"]] = (hit["feature_id"], share)

    inside = [loc for loc in localities if loc["feature_id"] in district_of]
    areas = {loc["feature_id"]: _area_km2(loc["geom"]) for loc in inside if loc.get("valid")}
    parents = [loc for loc in inside if loc.get("valid") and loc["geom"].geom_type in ("Polygon", "MultiPolygon")
               and 0 < areas[loc["feature_id"]] <= MAX_PARENT_AREA_KM2]
    p_geoms = [p["geom"] for p in parents]
    p_tree = STRtree(p_geoms) if p_geoms else None
    near_cands = [loc for loc in inside if loc.get("valid")]
    n_geoms = [c["geom"] for c in near_cands]
    n_tree = STRtree(n_geoms) if n_geoms else None
    deg = NEAREST_LOCALITY_MAX_M / 111_320.0 * 1.5

    relations: List[Dict[str, Any]] = []
    for loc in inside:
        fid = loc["feature_id"]
        pt = anchors[fid]
        own = loc["geom"] if loc.get("valid") and loc["geom"].geom_type in ("Polygon", "MultiPolygon") else None
        own_area = areas.get(fid, 0.0)
        best = None
        if p_tree is not None:
            for i in p_tree.query(pt):
                cand = parents[int(i)]
                cfid = cand["feature_id"]
                if cfid == fid or keys[cfid] == keys[fid] or not cand["geom"].covers(pt):
                    continue
                if own is not None:
                    if areas[cfid] <= own_area:
                        continue
                    share = _area_km2(own.intersection(cand["geom"])) / max(own_area, 1e-12)
                    if share < CHILD_SHARE_MIN:
                        continue
                if best is None or areas[cfid] < areas[best["feature_id"]]:
                    best = cand
        if best is not None:
            relations.append({"child": fid, "parent": best["feature_id"], "relation": "WITHIN",
                              "method": "POLYGON_CONTAINMENT", "confidence": "HIGH", "distance_m": None})
            continue
        nearest = None
        if n_tree is not None:
            for i in n_tree.query(pt.buffer(deg)):
                cand = near_cands[int(i)]
                cfid = cand["feature_id"]
                if cfid == fid or keys[cfid] == keys[fid]:
                    continue
                if own is not None and cand["geom"].geom_type in ("Polygon", "MultiPolygon") \
                        and areas.get(cfid, 0.0) <= own_area:
                    continue
                d = _edge_distance_m(cand["geom"], pt)
                if nearest is None or d < nearest[0]:
                    nearest = (d, cfid)
        if nearest and nearest[0] <= NEAREST_LOCALITY_MAX_M:
            relations.append({"child": fid, "parent": nearest[1], "relation": "ADJACENT", "method": "NEAREST",
                              "confidence": "LOW", "distance_m": round(nearest[0], 1)})

    # Same-as candidates (same normalised name, same place by geometry). Recorded, never merged.
    by_key: Dict[str, List[Dict[str, Any]]] = {}
    for loc in inside:
        by_key.setdefault(keys[loc["feature_id"]], []).append(loc)
    for group in by_key.values():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                ga, gb = a["geom"], b["geom"]
                pa, pb = anchors[a["feature_id"]], anchors[b["feature_id"]]
                rel = None
                if a.get("valid") and b.get("valid"):
                    polys = [g for g in (ga, gb) if g.geom_type in ("Polygon", "MultiPolygon")]
                    if len(polys) == 2:
                        inter = ga.intersection(gb).area
                        union = ga.union(gb).area
                        if union and inter / union >= SAME_AS_IOU_MIN:
                            rel = ("POLYGON_CONTAINMENT", "MEDIUM", None)
                    elif len(polys) == 1:
                        a_is_poly = ga.geom_type in ("Polygon", "MultiPolygon")
                        poly, other = (ga, pb) if a_is_poly else (gb, pa)
                        if poly.covers(other):
                            rel = ("POLYGON_CONTAINMENT", "MEDIUM", None)
                if rel is None and ga.geom_type == "Point" and gb.geom_type == "Point":
                    d = geodesic_distance_m(pa.x, pa.y, pb.x, pb.y)
                    if d <= SAME_AS_POINT_M:
                        rel = ("NEAREST", "LOW", round(d, 1))
                if rel:
                    relations.append({"child": a["feature_id"], "parent": b["feature_id"],
                                      "relation": "SAME_AS_CANDIDATE", "method": rel[0], "confidence": rel[1],
                                      "distance_m": rel[2]})
    return {"district": district_of, "relations": relations, "outside": outside}
