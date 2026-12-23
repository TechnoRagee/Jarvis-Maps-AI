"""
test_gis_municipal.py
---------------------
GIS P3 follow-up: OSM admin levels 8-10. Classifier (municipal bodies, zones, localities,
exclusions), municipal admin run (separate scope, external parent), combined locality import
from two downloads, and withdrawing a superseded VALIDATED run. Synthetic shapes and a
synthetic project folder in a temporary directory (no network, no real data).
Run: python tests/test_gis_municipal.py
"""
import hashlib
import json
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
TMP = tempfile.mkdtemp(prefix="gis_mun_test_")
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "GIS")

from shapely.geometry import box, mapping  # noqa: E402

from utils.gis import admin_importer as ai  # noqa: E402
from utils.gis import gis_config as cfg  # noqa: E402
from utils.gis import gis_database as db  # noqa: E402
from utils.gis import gis_importer as imp  # noqa: E402
from utils.gis import gis_repository as repo  # noqa: E402
from utils.gis import locality_importer as li  # noqa: E402
from utils.gis import osm_admin_classifier as oac  # noqa: E402

results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + label + ("" if cond else f"  -> {detail}"))


def raises(fn, exc=Exception):
    try:
        fn()
    except exc as e:
        return e
    return None


def ring(b):
    minx, miny, maxx, maxy = b.bounds
    return [{"lon": x, "lat": y} for x, y in ((minx, miny), (maxx, miny), (maxx, maxy), (minx, maxy), (minx, miny))]


def rel(osm_id, b, **tags):
    return {"type": "relation", "id": osm_id, "members": [{"type": "way", "ref": 1, "role": "outer", "geometry": ring(b)}],
            "tags": {"boundary": "administrative", "type": "boundary", **tags}}


# Synthetic layout: two districts D1 | D2; MCD = D1 + west half of D2; NDMC and DCB share the east half.
D1, D2 = box(77.0, 28.5, 77.1, 28.6), box(77.1, 28.5, 77.2, 28.6)
MCD, NDMC, DCB = box(77.0, 28.5, 77.15, 28.6), box(77.15, 28.5, 77.2, 28.55), box(77.15, 28.55, 77.2, 28.6)
OUTLINE = box(77.0, 28.5, 77.2, 28.6)

# ── Classifier ───────────────────────────────────────────────
districts = [{"feature_id": "osm:relation/1", "name": "D1", "geom": D1},
             {"feature_id": "osm:relation/2", "name": "D2", "geom": D2}]
cases = {
    "mcd": (rel(21180767, MCD, admin_level="8", name="Delhi"), MCD),
    "zone": (rel(900, D1, admin_level="9", name="Zone One"), D1),
    "colony9": (rel(901, box(77.01, 28.51, 77.02, 28.52), admin_level="9", name="Janakpuri"), box(77.01, 28.51, 77.02, 28.52)),
    "level8": (rel(902, box(77.03, 28.53, 77.06, 28.56), admin_level="8", name="Dwarka"), box(77.03, 28.53, 77.06, 28.56)),
    "forest": (rel(903, box(77.12, 28.52, 77.13, 28.53), admin_level="10", name="Ridge", leisure="nature_reserve"), None),
    "untagged": (rel(3866238, box(77.12, 28.54, 77.13, 28.55), admin_level="10", name="Mamurpur Forest"), None),
    "commercial": (rel(904, box(77.04, 28.57, 77.05, 28.58), admin_level="10", name="Nehru Place", landuse="commercial"), None),
    "unnamed": (rel(905, box(77.06, 28.57, 77.07, 28.58), admin_level="10"), None),
}
cls = {k: oac.classify(e, g if g is not None else box(77.12, 28.52, 77.13, 28.53), "DL", districts)[0]
       for k, (e, g) in cases.items()}
check("K1: listed municipal body -> municipality", cls["mcd"] == "municipality")
check("K2: level 9 outline with the same shape as a district -> municipal_zone", cls["zone"] == "municipal_zone")
check("K3: small level 9 outline -> locality", cls["colony9"] == "locality")
info = oac.classify(cases["level8"][0], cases["level8"][1], "DL", districts)
check("K4: level 8 that is not a municipal body -> locality, with a note", info[0] == "locality" and "note" in info[1])
check("K5: tagged or listed non-settlements, other landuse and unnamed -> excluded",
      [cls[k] for k in ("forest", "untagged", "commercial", "unnamed")] == ["excluded"] * 4, cls)
check("K6: an element already in the localities download -> already_locality",
      oac.classify(cases["colony9"][0], cases["colony9"][1], "DL", districts, ["osm:relation/901"])[0] == "already_locality")

# ── Setup: test DB, synthetic project folder, active districts ──
cfg.ensure_dirs()
DB = os.path.join(cfg.gis_dir(), "mun_test.db")
db.create_database(DB, db.ROLE_TEST)
OSM = next(s for s in imp.load_source_registry()["sources"] if s["source_id"] == "osm")
imp.register_source(DB, OSM)
imp.verify_source_licence(DB, "osm", "unit test")

fake_root = os.path.join(TMP, "project")
states = os.path.join(fake_root, "boundaries", "states")
os.makedirs(states)
outline_bytes = json.dumps({"name": "Delhi", "code": "DL", "polygon_geom": mapping(OUTLINE), "verified": True}).encode()
open(os.path.join(states, "DL.json"), "wb").write(outline_bytes)
json.dump({"files": {"DL.json": {"sha256": hashlib.sha256(outline_bytes).hexdigest(), "verified": True,
                                 "osm_relation": 1942586}}}, open(os.path.join(states, "manifest.json"), "w"))


def stage_admin(scope, units):
    rid = imp.create_run(DB, source_id="osm", dataset_kind="admin", coverage_scope=scope, source_version="t",
                         source_url="https://example.invalid/", original_crs="EPSG:4326", is_test=True)
    st = imp.open_staging(DB, rid)
    for sfid, geom, level, name, parent in units:
        repo.insert_feature(st, "admin_units", rid, source_feature_id=sfid, geometry=geom, level=level, name=name,
                            parent_feature_id=parent, state_code="DL")
    st.close()
    imp.finalize_staging(DB, rid)
    return rid


def write_download(layer, elements, stamp):
    folder = os.path.join(cfg.subdir("raw"), "osm", f"{layer}-DL-{stamp}")
    os.makedirs(folder)
    body = json.dumps({"osm3s": {"timestamp_osm_base": stamp}, "elements": elements}).encode()
    open(os.path.join(folder, "response.json"), "wb").write(body)
    json.dump({"state_code": "DL", "layer": layer, "endpoint": "https://example.invalid/", "downloaded_at_utc": stamp,
               "osm_base_timestamp": stamp, "files": {"response.json": {"sha256": hashlib.sha256(body).hexdigest()}}},
              open(os.path.join(folder, "manifest.json"), "w"))
    return folder


admin_elements = [
    rel(21180767, MCD, admin_level="8", name="Delhi", **{"name:hi": "दिल्ली"}),
    rel(21180662, NDMC, admin_level="8", name="New Delhi"),
    rel(3492183, DCB, admin_level="8", name="Delhi Cantonment"),
    rel(900, D1, admin_level="9", name="Zone One"),
    rel(901, box(77.01, 28.51, 77.02, 28.52), admin_level="9", name="Janakpuri"),
    rel(902, box(77.03, 28.53, 77.06, 28.56), admin_level="8", name="Dwarka"),
    rel(903, box(77.12, 28.52, 77.13, 28.53), admin_level="10", name="Ridge", leisure="nature_reserve"),
    rel(904, box(77.04, 28.57, 77.05, 28.58), admin_level="10", name="Nehru Place", landuse="commercial"),
    rel(905, box(77.06, 28.57, 77.07, 28.58), admin_level="10"),
    rel(906, box(77.015, 28.515, 77.016, 28.516), admin_level="10", name="Inner Block", landuse="residential"),
]
admin_folder = write_download("admin8-10", admin_elements, "2026-01-02T00-00-00Z")

e = raises(lambda: ai.import_municipal_layer("DL", DB, raw_folder=admin_folder, is_test=True, root=fake_root),
           ai.AdminImportError)
check("M1: refused while the state's districts are not ACTIVE", e is not None and "ACTIVE" in str(e))
r_dist = stage_admin("DL", [("relation/1942586", None, "union_territory", "Delhi", None),
                            ("relation/1", D1, "district", "D1", "osm:relation/1942586"),
                            ("relation/2", D2, "district", "D2", "osm:relation/1942586")])
imp.activate_run(DB, r_dist)

res = ai.import_municipal_layer("DL", DB, raw_folder=admin_folder, is_test=True, root=fake_root)
check("M2: municipal run VALIDATED: 3 bodies and 1 zone, 0 errors",
      res["status"] == "VALIDATED" and res["bodies"] == 3 and res["zones"] == 1 and res["validation"]["ERROR"] == 0, res)
imp.activate_run(DB, res["run_id"])
ro = db.open_readonly(DB)
all_units = [dict(r) for r in ro.execute("SELECT * FROM active_admin_units")]
units = {r["name"]: r for r in all_units if r["feature_id"] != "osm:relation/1942586"}   # UT and MCD share "Delhi"
check("M3: activating the municipal run leaves the district run ACTIVE (separate scope 'DL:municipal')",
      units["D1"]["coverage_scope"] == "DL" and units["Delhi"]["coverage_scope"] == "DL:municipal"
      and len(all_units) == 3 + 3 + 1, len(all_units))
check("M4: bodies hang under Delhi (another run), the zone under the MCD, with labels",
      units["Delhi"]["level"] == "municipality" and units["Delhi"]["parent_feature_id"] == "osm:relation/1942586"
      and units["Delhi"]["level_label"] == "Municipal Corporation of Delhi"
      and units["Zone One"]["level"] == "other" and units["Zone One"]["level_label"] == "MCD zone"
      and units["Zone One"]["parent_feature_id"] == "osm:relation/21180767")
check("M5: the zone records which district it has the same shape as",
      json.loads(units["Zone One"]["attributes_json"])["classification"]["same_shape_as_district"] == "osm:relation/1")
ro.close()
bad_root = os.path.join(TMP, "project_bad")
os.makedirs(os.path.join(bad_root, "boundaries", "states"))
for f in ("DL.json", "manifest.json"):
    open(os.path.join(bad_root, "boundaries", "states", f), "wb").write(open(os.path.join(states, f), "rb").read())
open(os.path.join(bad_root, "boundaries", "states", "DL.json"), "ab").write(b" ")
e = raises(lambda: ai.import_municipal_layer("DL", DB, raw_folder=admin_folder, is_test=True, root=bad_root),
           ai.AdminImportError)
check("M6: a changed reference outline is refused", e is not None and "checksum" in str(e))

# ── Combined locality import (two downloads) ─────────────────
loc_folder = write_download("localities", [
    {"type": "relation", "id": 906, "members": [{"type": "way", "ref": 1, "role": "outer",
                                                 "geometry": ring(box(77.015, 28.515, 77.016, 28.516))}],
     "tags": {"name": "Inner Block", "landuse": "residential", "boundary": "administrative", "admin_level": "10"}},
    {"type": "node", "id": 50, "lat": 28.5155, "lon": 77.0155, "tags": {"name": "Pocket P", "place": "neighbourhood"}},
], "2026-01-01T00-00-00Z")
r_old = li.import_state_localities("DL", DB, raw_folders=[loc_folder], is_test=True)
r_new = li.import_state_localities("DL", DB, raw_folders=[admin_folder, loc_folder], is_test=True)
rep = json.load(open(r_new["report"]["json"], encoding="utf-8"))
cats = {x["name"]: x["category"] for x in rep["not_imported"]}
check("C1: combined run VALIDATED: Janakpuri and Dwarka added from the admin download",
      r_new["status"] == "VALIDATED" and r_new["rows"]["localities"] == 4, r_new)
check("C2: bodies/zone listed as administrative units; forest, commercial area and unnamed excluded with categories",
      cats.get("Delhi") == "administrative_unit" and cats.get("Zone One") == "administrative_unit"
      and cats.get("Ridge") == "excluded_not_settlement" and cats.get("Nehru Place") == "excluded_other_landuse"
      and cats.get(None) == "excluded_unnamed", cats)
check("C3: a boundary in both downloads is imported once (counted as already in the localities download)",
      rep["admin_layer_already_in_localities_download"] == 1)
check("C4: run records both downloads and their checksums",
      [s["layer"] for s in rep["raw_sources"]] == ["localities", "admin8-10"]
      and all(len(s["sha256"]) == 64 for s in rep["raw_sources"]))
live = db.open_readonly(DB)
staging_path = live.execute("SELECT staging_path FROM dataset_import_runs WHERE run_id = ?",
                            (r_new["run_id"],)).fetchone()[0]
live.close()
st = db.open_readonly(staging_path)
rels = {(r["child_feature_id"], r["relation"]): r["parent_feature_id"] for r in st.execute(
    "SELECT * FROM locality_relationships WHERE parent_table = 'localities'")}
types = {r["name"]: r["locality_type"] for r in st.execute("SELECT name, locality_type FROM localities")}
attrs = {r["name"]: json.loads(r["attributes_json"]) for r in st.execute("SELECT name, attributes_json FROM localities")}
st.close()
check("C5: nesting across downloads: Inner Block (localities download) WITHIN Janakpuri (admin download)",
      rels.get(("osm:relation/906", "WITHIN")) == "osm:relation/901", rels)
check("C6: types from tags (admin_boundary_level_9) and the level-8 note kept in attributes",
      types["Janakpuri"] == "admin_boundary_level_9" and "note" in attrs["Dwarka"].get("classification", {}))

# ── Withdraw the superseded VALIDATED run ────────────────────
e = raises(lambda: imp.withdraw_run(DB, r_old["run_id"], res["run_id"], "wrong kind"), imp.GisImportError)
check("W1: withdrawing needs a newer run of the same kind and scope", e is not None)
imp.withdraw_run(DB, r_old["run_id"], r_new["run_id"], "replaced by the combined run")
st_ = {r["run_id"]: r["status"] for r in imp.status_report(DB)["runs"]}
check("W2: the old run is SUPERSEDED and can no longer be activated",
      st_[r_old["run_id"]] == "SUPERSEDED"
      and isinstance(raises(lambda: imp.activate_run(DB, r_old["run_id"]), imp.GisImportError), imp.GisImportError))
act = imp.activate_run(DB, r_new["run_id"])
rb = imp.rollback_run(DB, r_new["run_id"], "test")
check("W3: rolling back the new run does not re-activate the withdrawn run",
      rb["reactivated_run_id"] is None and act["replaced_run_id"] is None)

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
