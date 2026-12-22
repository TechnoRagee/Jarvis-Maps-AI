"""
fetch_admin_boundaries.py
-------------------------
One-time downloader for a state's district (admin_level 5) and sub-district
(admin_level 6) boundaries from OpenStreetMap (Phase 2, B2).

Writes to boundaries/admin/<STATE>/ and never touches existing boundary files:
  districts.geojson      FeatureCollection, one feature per district
  subdistricts.geojson   FeatureCollection, one feature per sub-district (tehsil) - only
                         written when OSM has such boundaries (Delhi has none; the manifest
                         records this under "not_available")
  manifest.json          source, query, download time, licence (ODbL), checksums,
                         verification results

Usage:
  python tools/fetch_admin_boundaries.py DL            # Delhi (default)
  python tools/fetch_admin_boundaries.py DL --force    # replace an earlier download

Verification (the files are written only if every check passes):
  - every feature has a name, a valid non-empty polygon and an OSM relation ID
  - every feature lies inside the state boundary (>= 90% of its area)
  - districts cover >= 95% of the state and overlap each other < 2%
  - every sub-district lies inside exactly one district (>= 90% of its area)
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from shapely.geometry import LineString, mapping, shape  # noqa: E402
from shapely.ops import polygonize, unary_union  # noqa: E402

from utils.area_explorer import (  # noqa: E402
    INDIA_STATES_REGISTRY,
    fetch_overpass_with_backoff,
    load_state_boundary,
)

LICENCE = {
    "name": "Open Database License (ODbL) 1.0",
    "url": "https://opendatacommons.org/licenses/odbl/1-0/",
    "attribution": "© OpenStreetMap contributors",
    "copyright_url": "https://www.openstreetmap.org/copyright",
}
LEVELS = {"5": "districts", "6": "subdistricts"}


def _relation_polygon(rel: dict):
    """Builds a shapely (Multi)Polygon from a relation's outer / inner member ways."""
    outer, inner = [], []
    for m in rel.get("members", []):
        if m.get("type") != "way" or len(m.get("geometry") or []) < 2:
            continue
        line = LineString([(p["lon"], p["lat"]) for p in m["geometry"]])
        (inner if m.get("role") == "inner" else outer).append(line)
    if not outer:
        return None
    shell = unary_union(list(polygonize(unary_union(outer))))
    if inner:
        holes = unary_union(list(polygonize(unary_union(inner))))
        shell = shell.difference(holes)
    if not shell.is_valid:
        shell = shell.buffer(0)
    return None if shell.is_empty else shell


def _feature(rel: dict, geom) -> dict:
    tags = rel.get("tags", {})
    return {
        "type": "Feature",
        "geometry": mapping(geom),
        "properties": {
            "name": tags.get("name:en") or tags.get("name", ""),
            "name_local": tags.get("name", ""),
            "admin_level": tags.get("admin_level", ""),
            "osm_type": "relation",
            "osm_id": rel.get("id"),
            "wikidata": tags.get("wikidata", ""),
            "ref": tags.get("ref", ""),
        },
    }


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(state_code: str, force: bool = False) -> int:
    code = state_code.upper()
    info = INDIA_STATES_REGISTRY.get(code)
    if not info or not info.get("osm_relation"):
        print(f"Unknown state code or no OSM relation: {code}")
        return 2
    out_dir = os.path.join(ROOT, "boundaries", "admin", code)
    manifest_path = os.path.join(out_dir, "manifest.json")
    if os.path.exists(manifest_path) and not force:
        print(f"{manifest_path} already exists. Use --force to replace this download.")
        return 1

    state = load_state_boundary(code)
    if not state or not state.get("verified"):
        print("A verified state boundary is required for checking the download.")
        return 2
    state_geom = shape(state["polygon_geom"])
    if not state_geom.is_valid:
        state_geom = state_geom.buffer(0)

    query = f"""
    [out:json][timeout:180];
    rel({info['osm_relation']});
    map_to_area->.st;
    rel(area.st)["boundary"="administrative"]["admin_level"~"^(5|6)$"];
    out geom;
    """
    print(f"Downloading admin_level 5/6 boundaries for {info['name']} from Overpass...")
    resp, why = fetch_overpass_with_backoff(query, max_retries=4, log=lambda m, l="info": print(m))
    if resp is None:
        print(f"Download failed: {why}")
        return 3
    elements = resp.json().get("elements", [])

    layers = {"districts": [], "subdistricts": []}
    problems = []
    skipped_outside = []
    for rel in elements:
        if rel.get("type") != "relation":
            continue
        tags = rel.get("tags", {})
        layer = LEVELS.get(str(tags.get("admin_level")))
        name = tags.get("name:en") or tags.get("name")
        if not layer:
            continue
        geom = _relation_polygon(rel)
        if geom is None or not name:
            problems.append(f"relation/{rel.get('id')} ({name or 'no name'}): no usable polygon")
            continue
        inside = geom.intersection(state_geom).area / geom.area if geom.area else 0
        if inside < 0.9:
            skipped_outside.append(f"{name} (relation/{rel.get('id')}, {inside:.0%} inside)")
            continue
        layers[layer].append((rel, geom))

    # ── Verification ─────────────────────────────────────────────
    checks = {}
    d_geoms = [g for _, g in layers["districts"]]
    if not d_geoms:
        problems.append("no districts found")
    else:
        union = unary_union(d_geoms)
        coverage = union.intersection(state_geom).area / state_geom.area
        overlap = (sum(g.area for g in d_geoms) - union.area) / union.area
        checks["district_count"] = len(d_geoms)
        checks["district_coverage_of_state_pct"] = round(coverage * 100, 2)
        checks["district_overlap_pct"] = round(overlap * 100, 3)
        if coverage < 0.95:
            problems.append(f"districts cover only {coverage:.1%} of the state")
        if overlap > 0.02:
            problems.append(f"districts overlap each other by {overlap:.1%}")

    unmatched = []
    for rel, g in layers["subdistricts"]:
        hits = [dname for drel, dg in layers["districts"]
                for dname in [drel["tags"].get("name:en") or drel["tags"].get("name")]
                if dg.intersection(g).area / g.area >= 0.9]
        if len(hits) != 1:
            unmatched.append(f"{rel['tags'].get('name')} -> {hits or 'no district'}")
    checks["subdistrict_count"] = len(layers["subdistricts"])
    if not layers["subdistricts"]:
        print("Note: no sub-district (admin_level 6) boundaries exist in OSM for this state.")
    checks["subdistricts_not_in_exactly_one_district"] = unmatched
    if unmatched:
        problems.append(f"{len(unmatched)} sub-district(s) not inside exactly one district")
    checks["excluded_outside_state"] = skipped_outside

    print(json.dumps(checks, indent=2, ensure_ascii=False))
    if problems:
        print("VERIFICATION FAILED - nothing written:")
        for p in problems:
            print("  -", p)
        return 4

    # ── Write ────────────────────────────────────────────────────
    os.makedirs(out_dir, exist_ok=True)
    files = {}
    not_available = {}
    for layer, items in layers.items():
        path = os.path.join(out_dir, f"{layer}.geojson")
        if not items:
            # Never ship an empty layer: record that OSM has no such boundaries here
            not_available[f"{layer}.geojson"] = (
                f"OpenStreetMap has no admin_level {[k for k, v in LEVELS.items() if v == layer][0]} "
                f"boundaries for {info['name']} at the download time; this layer is not provided.")
            if os.path.exists(path):
                os.remove(path)   # only a file written by an earlier run of this tool
            continue
        fc = {"type": "FeatureCollection",
              "features": [_feature(rel, g) for rel, g in sorted(items, key=lambda x: x[0]["tags"].get("name", ""))]}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(fc, f, ensure_ascii=False)
        files[f"{layer}.geojson"] = {"features": len(items), "sha256": _sha256(path),
                                     "names": [it[0]["tags"].get("name:en") or it[0]["tags"].get("name") for it in items]}

    manifest = {
        "state_code": code,
        "state_name": info["name"],
        "state_osm_relation": info["osm_relation"],
        "source": "OpenStreetMap, downloaded through the Overpass API",
        "overpass_query": " ".join(query.split()),
        "downloaded_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "admin_levels": {"5": "district", "6": "sub-district (tehsil)"},
        "licence": LICENCE,
        "notes": "Boundaries reflect OpenStreetMap at the download time. Re-run this tool with --force to refresh.",
        "files": files,
        "not_available": not_available,
        "verification": checks,
        "generator": "tools/fetch_admin_boundaries.py",
    }
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print(f"Wrote {len(files)} layer file(s) and manifest.json to {out_dir}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("state", nargs="?", default="DL")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    sys.exit(fetch(a.state, a.force))
