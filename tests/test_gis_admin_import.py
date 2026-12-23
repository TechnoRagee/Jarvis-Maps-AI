"""
test_gis_admin_import.py
------------------------
GIS P2: Delhi administrative boundaries, end to end, in a temporary GIS folder.
Uses the real, already-verified project files boundaries/admin/DL (OSM districts) and
boundaries/states/DL.json (reference outline) - read only. Covers raw preservation, tamper
refusal, staging, validation report, activation in a test database, point-in-district
lookups (agreeing with the app's existing district authority), supersession with geometry
versions, rollback, and the production gate (unverified licence -> no activation).
Run: python tests/test_gis_admin_import.py
"""
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
TMP = tempfile.mkdtemp(prefix="gis_admin_test_")
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "GIS")

from shapely.geometry import Point, shape  # noqa: E402

from utils.gis import admin_importer as ai  # noqa: E402
from utils.gis import gis_config as cfg  # noqa: E402
from utils.gis import gis_database as db  # noqa: E402
from utils.gis import gis_importer as imp  # noqa: E402
from utils.gis import gis_repository as repo  # noqa: E402
from utils.gis import gis_search as gs  # noqa: E402
from utils.gis import spatial_engine as se  # noqa: E402
from utils.gis.geometry_handler import from_wkb  # noqa: E402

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


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


SRC = {k: v for k, v in ai._paths("DL").items()}
SRC_BEFORE = {k: (sha(p), os.path.getmtime(p)) for k, p in SRC.items()}
MANIFEST = json.load(open(SRC["admin_manifest"], encoding="utf-8"))

cfg.ensure_dirs()
DB = os.path.join(cfg.gis_dir(), "admin_test.db")
db.create_database(DB, db.ROLE_TEST)

# ── Tampered source is refused before any run is created ─────
fake_root = os.path.join(TMP, "fake_project")
for k, p in SRC.items():
    rel = os.path.relpath(p, ROOT)
    os.makedirs(os.path.dirname(os.path.join(fake_root, rel)), exist_ok=True)
    shutil.copyfile(p, os.path.join(fake_root, rel))
with open(os.path.join(fake_root, "boundaries", "admin", "DL", "districts.geojson"), "a", encoding="utf-8") as fh:
    fh.write(" ")
e = raises(lambda: ai.import_state_admin("DL", DB, is_test=True, root=fake_root), ai.AdminImportError)
check("T1: a districts file that no longer matches its manifest checksum is refused",
      e is not None and "does not match its manifest" in str(e), e)
check("T2: ...and no run was created", imp.status_report(DB)["runs"] == [])

# ── Import (run 1) ───────────────────────────────────────────
r1 = ai.import_state_admin("DL", DB, is_test=True)
check("I1: Delhi import is VALIDATED with 0 errors and 0 warnings",
      r1["status"] == "VALIDATED" and r1["validation"]["ERROR"] == 0 and r1["validation"]["WARNING"] == 0, r1)
check("I2: 14 admin units (Delhi + 13 districts), 14 names, 13 geometry versions staged",
      r1["rows"]["admin_units"] == 14 and r1["rows"]["alternate_names"] == 14 and r1["rows"]["geometry_versions"] == 13,
      r1["rows"])
rep = json.load(open(r1["report"]["json"], encoding="utf-8"))
v = rep["validation"]
check("I3: report: districts cover 100% of the outline, no overlaps, all 13 official names matched",
      v["checks"]["coverage_of_reference_district"] >= 0.999 and v["checks"]["max_pairwise_overlap"] == 0.0
      and v["checks"]["reference_names_district"]["missing"] == []
      and v["checks"]["reference_names_district"]["not_in_reference"] == [], v["checks"])
areas = sum(u["area_km2"] for u in v["unit_summary"] if u["level"] == "district")
check("I4: district areas add up to the reference outline (±0.5%)",
      abs(areas - v["checks"]["reference_area_km2"]) / v["checks"]["reference_area_km2"] < 0.005,
      (areas, v["checks"]["reference_area_km2"]))
check("I5: the only note is that Delhi's own outline was not imported (Survey of India for outlines)",
      [f["rule"] for f in v["findings"]] == ["geometry_not_imported"])
check("I6: Markdown report written next to the JSON report", os.path.isfile(r1["report"]["markdown"]))

raw_dir = os.path.join(cfg.subdir("raw"), "osm", "overpass-2026-12-22T06-40-30Z")
files = sorted(os.listdir(raw_dir))
check("R1: source files preserved under raw\\osm\\<version>\\ with SHA256SUMS",
      files == ["DL.json", "SHA256SUMS.txt", "districts.geojson", "manifest.json", "states_manifest.json"], files)
check("R2: preserved districts file matches the manifest checksum and is read-only",
      sha(os.path.join(raw_dir, "districts.geojson")) == MANIFEST["files"]["districts.geojson"]["sha256"]
      and not os.stat(os.path.join(raw_dir, "districts.geojson")).st_mode & stat.S_IWRITE)
ro = db.open_readonly(DB)
run = dict(ro.execute("SELECT * FROM dataset_import_runs WHERE run_id = ?", (r1["run_id"],)).fetchone())
check("R3: run records source version, download time, checksum, raw path and original CRS",
      run["source_version"] == "overpass-2026-12-22T06:40:30Z" and run["downloaded_at"] == MANIFEST["downloaded_at_utc"]
      and run["file_sha256"] == MANIFEST["files"]["districts.geojson"]["sha256"] and run["raw_path"] == raw_dir
      and run["original_crs"] == "EPSG:4326" and run["status"] == "VALIDATED")
src = dict(ro.execute("SELECT * FROM feature_sources WHERE source_id = 'osm'").fetchone())
check("R4: OSM source registered from the approved registry, licence NOT verified",
      "ODbL" in src["licence_name"] and src["licence_verified"] == 0)
ro.close()

# ── Activation requires the licence to be verified ───────────
e = raises(lambda: imp.activate_run(DB, r1["run_id"]), imp.GisImportError)
check("G1: activation is refused while the OSM licence is unverified", e is not None and "licence" in str(e))
imp.verify_source_licence(DB, "osm", "unit test")
act = imp.activate_run(DB, r1["run_id"])
check("G2: after verification run 1 activates; integrity ok", act["integrity"]["ok"])

ro = db.open_readonly(DB)
districts = [dict(r) for r in ro.execute("SELECT * FROM active_admin_units WHERE level = 'district'")]
check("Q1: 13 active districts, each with parent Delhi, ODbL attribution and source version",
      len(districts) == 13 and all(d["parent_feature_id"] == "osm:relation/1942586" for d in districts)
      and all("OpenStreetMap" in d["attribution"] and d["source_version"].startswith("overpass-") for d in districts))
ok = True
for d in districts:
    p = from_wkb(d["geom_wkb"]).representative_point()
    hits = se.features_containing_point(ro, "admin_units", p.x, p.y)
    names = sorted(h["name"] for h in hits if h["level"] == "district")
    if names != [d["name"]]:
        ok = False
        print("   mismatch", d["name"], names)
check("Q2: a point inside each district finds exactly that district (RTree + exact check)", ok)
check("Q3: a point outside Delhi (Gurugram) finds no district",
      [h for h in se.features_containing_point(ro, "admin_units", 77.0266, 28.4595) if h["level"] == "district"] == [])
check("Q4: name search finds districts and Delhi",
      [h["name"] for h in gs.search_names(ro, "outer north")] == ["Outer North Delhi"]
      and "Delhi" in [h["name"] for h in gs.search_names(ro, "delhi", limit=20)])

# Agreement with the app's existing district authority (utils.area_explorer / locality_resolver)
from utils.area_explorer import load_state_districts  # noqa: E402

existing = {n: shape(i["polygon_geom"]) for n, i in load_state_districts("DL").items()}
agree, compared = 0, 0
for ix in range(40):
    for iy in range(40):
        lon, lat = 76.84 + ix * 0.0128, 28.41 + iy * 0.0122
        gis = [h["name"] for h in se.features_containing_point(ro, "admin_units", lon, lat) if h["level"] == "district"]
        app = [n for n, g in existing.items() if g.covers(Point(lon, lat))]
        if gis or app:
            compared += 1
            agree += sorted(gis) == sorted(app)
check(f"Q5: GIS district lookup agrees with the app's existing district lookup on all {compared} grid points",
      compared > 500 and agree == compared, (agree, compared))
ro.close()

# ── Second import supersedes, with geometry version 2 ────────
r2 = ai.import_state_admin("DL", DB, is_test=True)
check("S1: re-import of the same version reuses the preserved files and validates",
      r2["status"] == "VALIDATED" and sorted(os.listdir(raw_dir)) == files)
imp.activate_run(DB, r2["run_id"])
ro = db.open_readonly(DB)
vers = sorted({r[0] for r in ro.execute("SELECT version FROM geometry_versions WHERE run_id = ?", (r2["run_id"],))})
check("S2: run 2 ACTIVE, run 1 SUPERSEDED; run 2 geometries recorded as version 2",
      [r["status"] for r in imp.status_report(DB)["runs"]] == ["SUPERSEDED", "ACTIVE"] and vers == [2], vers)
check("S3: still exactly 14 active admin units (no duplicates across runs)", repo.count_active(ro, "admin_units") == 14)
ro.close()

# ── Rollback ─────────────────────────────────────────────────
rb = imp.rollback_run(DB, r2["run_id"], "P2 rollback test")
ro = db.open_readonly(DB)
check("B1: rollback re-activates run 1 cleanly (14 units, integrity ok)",
      rb["reactivated_run_id"] == r1["run_id"] and repo.count_active(ro, "admin_units") == 14
      and db.integrity_report(ro)["ok"])
ro.close()

# ── Production-role database: validated, never activated without licence verification ──
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "PROD")
cfg.ensure_dirs()
prod = db.init_production_database()
rp = ai.import_state_admin("DL", prod)
e = raises(lambda: imp.activate_run(prod, rp["run_id"]), imp.GisImportError)
ro = db.open_readonly(prod)
check("P1: in a production-role database the real import is VALIDATED (not test data) but not activated",
      rp["status"] == "VALIDATED" and e is not None and "licence" in str(e) and repo.count_active(ro, "admin_units") == 0
      and ro.execute("SELECT is_test FROM dataset_import_runs").fetchone()[0] == 0)
ro.close()

check("Z1: the project's source files were only read (checksums and times unchanged)",
      {k: (sha(p), os.path.getmtime(p)) for k, p in SRC.items()} == SRC_BEFORE)

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
