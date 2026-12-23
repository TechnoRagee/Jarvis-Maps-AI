"""
compare_gis_localities.py
-------------------------
GIS P3 acceptance check: compares GIS locality resolution with the application's existing
resolver (utils.locality_resolver) on Area Explorer's saved records for a state.

Read only:
  - jarvis_maps.db is opened with mode=ro&immutable=1 (no -wal/-shm, nothing written);
  - the GIS run is read from its staging database (or the live database once active).
The app's resolver runs on in-memory copies; Area Explorer's records are not changed.

For every Area Explorer record of the state:
  District   app: utils.locality_resolver.apply_district_authority (boundaries/admin)
             GIS: active admin_units containing the record's point
  Parent     app: resolve_parent_areas over the Area Explorer record set (HIGH = containment)
             GIS: smallest GIS locality outline (valid, <= 60 km², different name, larger than
                  the record's own outline) that contains the record's point
Each disagreement gets an explanation category.

Output: <GIS>\\imports\\reports\\compare_run_<id>_area_explorer.{json,md}
Usage:  python tools/compare_gis_localities.py --run 2 [--state DL]
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import pathlib
import re
import sqlite3
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from shapely.geometry import Point, shape  # noqa: E402
from shapely.strtree import STRtree  # noqa: E402

from utils import locality_resolver as app_resolver  # noqa: E402
from utils.area_dedup import name_key  # noqa: E402
from utils.gis import gis_config as cfg  # noqa: E402
from utils.gis import gis_database as gdb  # noqa: E402
from utils.gis.coordinate_transformer import geodesic_area_m2  # noqa: E402
from utils.gis.geometry_handler import from_wkb  # noqa: E402
from utils.gis.locality_resolver import CHILD_SHARE_MIN, MAX_PARENT_AREA_KM2  # noqa: E402

_ID = re.compile(r"\((osm:[a-z]+/\d+)\)\s*$")


def _km2(g) -> float:
    return geodesic_area_m2(g) / 1e6


def load_app_records(state: str):
    path = os.path.join(ROOT, "jarvis_maps.db")
    conn = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        "SELECT osm_id, name, settlement_type, display_type, latitude, longitude, geojson, source, state_code "
        "FROM area_explorer_results WHERE state_code = ?", (state,))]
    conn.close()
    return rows


def compare(run_id: int, state: str = "DL"):
    live_path = cfg.gis_db_path()
    live = gdb.open_readonly(live_path)
    run = dict(live.execute("SELECT * FROM dataset_import_runs WHERE run_id = ?", (run_id,)).fetchone())
    districts = [(r["feature_id"], r["name"], from_wkb(r["geom_wkb"])) for r in live.execute(
        "SELECT feature_id, name, geom_wkb FROM active_admin_units WHERE level='district' AND coverage_scope=?",
        (state,))]
    live.close()
    src = run["staging_path"] if run["status"] in ("VALIDATED", "STAGING") else live_path
    gconn = gdb.open_readonly(src)
    glocs = [dict(r) for r in gconn.execute(
        "SELECT feature_id, name, geom_wkb, geom_valid, geom_kind FROM localities WHERE run_id = ?", (run_id,))]
    gconn.close()
    gis_ids = {g["feature_id"] for g in glocs}
    parents = []
    for g in glocs:
        if g["geom_valid"] and g["geom_kind"] == "polygon":
            geom = from_wkb(g["geom_wkb"])
            a = _km2(geom)
            if 0 < a <= MAX_PARENT_AREA_KM2:
                parents.append((g["feature_id"], g["name"], geom, a))
    p_tree = STRtree([p[2] for p in parents])
    d_tree = STRtree([d[2] for d in districts])

    app = load_app_records(state)
    app_copy = copy.deepcopy(app)
    app_resolver.resolve_localities(app_copy, city="Delhi" if state == "DL" else "", state_code_hint=state)
    app_ids = {f"osm:{r['osm_id']}": r for r in app}
    non_parent_types = app_resolver._NON_PARENT_TYPES

    rows, cats = [], Counter()
    d_cmp = Counter()
    for rec, res in zip(app, app_copy):
        lat, lon = float(rec["latitude"] or 0), float(rec["longitude"] or 0)
        pt = Point(lon, lat)
        gis_d = next((d[1] for i in d_tree.query(pt) for d in [districts[int(i)]] if d[2].covers(pt)), "")
        app_d = res.get("district") if res.get("district_source") else ""
        d_cmp["both_same" if gis_d and gis_d == app_d else "both_empty_outside_state" if not gis_d and not app_d
              else "different"] += 1

        own = None
        if rec.get("geojson"):
            try:
                g = shape(json.loads(rec["geojson"]))
                if g.geom_type in ("Polygon", "MultiPolygon") and g.is_valid:
                    own = g
            except Exception:
                own = None
        own_a = _km2(own) if own is not None else 0.0
        best = None
        for i in p_tree.query(pt):
            fid, nm, geom, a = parents[int(i)]
            if fid == f"osm:{rec['osm_id']}" or name_key(nm) == name_key(rec["name"] or "") or not geom.covers(pt):
                continue
            if own is not None and (a <= own_a or _km2(own.intersection(geom)) / max(own_a, 1e-12) < CHILD_SHARE_MIN):
                continue
            if best is None or a < best[3]:
                best = (fid, nm, geom, a)
        gis_parent = best[0] if best else ""
        app_parent = ""
        if res.get("parent_confidence") == "HIGH":
            m = _ID.search(res.get("parent_source") or "")
            app_parent = m.group(1) if m else ""

        if not gis_d:
            cat = "record outside the state's districts (GIS does not resolve it)"
        elif gis_parent == app_parent:
            cat = "same parent" if gis_parent else "neither found a containing parent"
        elif gis_parent and not app_parent:
            ap = app_ids.get(gis_parent)
            if ap is None:
                cat = "GIS parent outline is not in the Area Explorer harvest"
            elif str(ap.get("settlement_type") or "").lower() in non_parent_types:
                cat = f"app excludes this parent type ({ap.get('settlement_type')})"
            else:
                cat = "only GIS found a containing parent (other)"
        elif app_parent and not gis_parent:
            if app_parent not in gis_ids:
                cat = "app parent is not in the GIS download (not a fetched type, or outside the state)"
            elif own is not None:
                cat = "app parent holds the point but < 90% of the record's outline (GIS rule)"
            else:
                cat = "only the app found a containing parent (other)"
        else:
            ga = best[3]
            ap = app_ids.get(gis_parent)
            if ap is None:
                cat = "GIS found a smaller containing outline not in the Area Explorer harvest"
            elif str(ap.get("settlement_type") or "").lower() in non_parent_types:
                cat = f"GIS uses the immediate container; app excludes its type ({ap.get('settlement_type')})"
            else:
                cat = f"different parent (other; GIS parent {ga:.2f} km²)"
        cats[cat] += 1
        rows.append({"osm_id": rec["osm_id"], "name": rec["name"], "settlement_type": rec["settlement_type"],
                     "district_app": app_d, "district_gis": gis_d, "parent_app": app_parent,
                     "parent_gis": gis_parent, "category": cat})
    return {"run_id": run_id, "state": state, "records": len(app), "district": dict(d_cmp),
            "parent_categories": dict(cats.most_common()), "rows": rows}


def write(result):
    folder = cfg.subdir(os.path.join("imports", "reports"))
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, f"compare_run_{result['run_id']}_area_explorer")
    with open(cfg.assert_writable(base + ".json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=1)
    n = result["records"]
    lines = [f"# GIS run {result['run_id']} vs the app's resolver - Area Explorer {result['state']} records ({n})", "",
             "## District", ""] + [f"- {k}: {v}" for k, v in result["district"].items()] + [
             "", "## Parent locality", "", "| Category | Records | Share |", "|---|---|---|"] + [
             f"| {k} | {v} | {v / n:.1%} |" for k, v in result["parent_categories"].items()] + [
             "", "## Examples of differences (first 30)", "",
             "| Record | Type | App parent | GIS parent | Category |", "|---|---|---|---|---|"] + [
             f"| {r['name']} (osm:{r['osm_id']}) | {r['settlement_type']} | {r['parent_app']} | {r['parent_gis']} | "
             f"{r['category']} |" for r in [x for x in result["rows"]
                                            if x["category"] not in ("same parent", "neither found a containing parent")][:30]]
    with open(cfg.assert_writable(base + ".md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return base + ".md"


def main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=int, required=True)
    ap.add_argument("--state", default="DL")
    args = ap.parse_args(argv)
    res = compare(args.run, args.state)
    path = write(res)
    print(path)
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
