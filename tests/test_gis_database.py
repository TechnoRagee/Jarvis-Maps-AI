"""
test_gis_database.py
--------------------
GIS P1: jarvis_gis.db schema, path guards, RTree and FTS5 upkeep, constraints, integrity
checks, backup / prune / restore, read-only connections, geometry and CRS helpers.
Everything runs in a temporary JARVIS_GIS_DIR with synthetic shapes (no geographical data).
Run: python tests/test_gis_database.py
"""
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
TMP = tempfile.mkdtemp(prefix="gis_db_test_")
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "GIS")

from shapely.geometry import LineString, Point, Polygon, box  # noqa: E402

from utils.gis import coordinate_transformer as ct  # noqa: E402
from utils.gis import geometry_handler as gh  # noqa: E402
from utils.gis import gis_config as cfg  # noqa: E402
from utils.gis import gis_database as db  # noqa: E402
from utils.gis import gis_repository as repo  # noqa: E402
from utils.gis import gis_importer as imp  # noqa: E402
from utils.gis import spatial_engine as se  # noqa: E402
from utils.gis import gis_search as gs  # noqa: E402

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


# ── Paths and guards ─────────────────────────────────────────
saved = os.environ.pop("JARVIS_GIS_DIR")
default_dir = cfg.gis_dir()
os.environ["JARVIS_GIS_DIR"] = saved
expected_default = os.path.join(os.environ.get("LOCALAPPDATA", ""), "JarvisMapsAI", "GIS")
check("P1: default GIS folder is %LOCALAPPDATA%\\JarvisMapsAI\\GIS (also in development)",
      os.path.normcase(default_dir) == os.path.normcase(expected_default), default_dir)
check("P2: override JARVIS_GIS_DIR is honoured", cfg.gis_dir() == os.path.abspath(saved))
os.environ["JARVIS_GIS_DIR"] = os.path.join(ROOT, "gis_inside_project")
check("P3: a GIS folder inside the application folder is refused",
      isinstance(raises(cfg.gis_dir), cfg.GisPathError))
os.environ["JARVIS_GIS_DIR"] = saved
base = cfg.ensure_dirs()
check("P4: ensure_dirs creates every sub-folder",
      all(os.path.isdir(os.path.join(base, s)) for s in cfg.SUBDIRS))
blocked = [
    os.path.join(base, "jarvis_maps.db"),
    os.path.join(base, "JARVIS_MAPS.DB-wal"),
    os.path.join(base, "geo_cache.db"),
    os.path.join(base, "pin_directory.db-journal"),
    os.path.join(base, "exports", "out.xlsx"),
    os.path.join(ROOT, "jarvis_maps.db"),
    os.path.join(ROOT, "boundaries", "admin", "DL", "x.geojson"),
    os.path.join(ROOT, "anything.db"),
    os.path.join(TMP, "outside_gis_dir.db"),
    os.path.join(os.environ.get("LOCALAPPDATA", TMP), "JarvisMapsAI", "jarvis_maps.db"),
]
refused = [p for p in blocked if isinstance(raises(lambda p=p: cfg.assert_writable(p)), cfg.GisPathError)]
check("P5: every protected or outside path is refused for writing", len(refused) == len(blocked),
      set(blocked) - set(refused))
os.environ["JARVIS_DB_FILE"] = os.path.join(base, "custom_main.db")
check("P6: a JARVIS_DB_FILE main database inside the GIS folder is still refused",
      isinstance(raises(lambda: cfg.assert_writable(os.path.join(base, "custom_main.db"))), cfg.GisPathError))
os.environ.pop("JARVIS_DB_FILE")
check("P7: a normal GIS path is allowed",
      cfg.assert_writable(os.path.join(base, "staging", "run_1.db")).endswith("run_1.db"))

# ── Schema ───────────────────────────────────────────────────
path = db.init_production_database()
check("S1: production database created at <GIS>\\jarvis_gis.db", path == cfg.gis_db_path() and os.path.isfile(path))
ro = db.open_readonly(path)
names = {r["name"]: r["type"] for r in ro.execute("SELECT name, type FROM sqlite_master")}
expected_tables = {"gis_metadata", "feature_sources", "dataset_import_runs", "admin_units", "localities",
                   "locality_relationships", "alternate_names", "roads", "buildings", "water_features",
                   "points_of_interest", "postal_codes", "post_offices", "geometry_versions", "quality_issues"}
check("S2: all 15 approved tables exist", expected_tables <= set(names), expected_tables - set(names))
check("S3: an RTree index and an active view per feature table",
      all(f"{t}_rtree" in names and f"active_{t}" in names for t in db.FEATURE_TABLES))
check("S4: FTS5 table names_fts exists", "names_fts" in names)
check("S5: metadata records role, schema version and storage CRS",
      db.database_role(ro) == "production" and db.get_meta(ro, "schema_version") == "1"
      and db.get_meta(ro, "storage_crs") == "EPSG:4326")
check("S6: WAL journal mode on the live database", ro.execute("PRAGMA journal_mode").fetchone()[0] == "wal")
check("S7: fresh database passes the full integrity report", db.integrity_report(ro)["ok"])
check("S8: read-only connection cannot write",
      isinstance(raises(lambda: ro.execute("INSERT INTO gis_metadata VALUES ('x','y')"), sqlite3.OperationalError),
                 sqlite3.OperationalError))
ro.close()
check("S9: init is idempotent and refuses to create over an existing file",
      db.init_production_database() == path
      and isinstance(raises(lambda: db.create_database(path, "production")), db.GisDatabaseError))

# ── A test database with one staging run for the trigger / constraint checks ──
tdb = os.path.join(base, "unit_test.db")
db.create_database(tdb, db.ROLE_TEST)
imp.register_source(tdb, {"source_id": "synthetic", "name": "Synthetic shapes", "url": "https://example.invalid/",
                          "licence_name": "test-only", "attribution": "test"})
run_id = imp.create_run(tdb, source_id="synthetic", dataset_kind="localities", coverage_scope="TEST",
                        source_version="v1", source_url="https://example.invalid/", original_crs="EPSG:4326",
                        is_test=True)
st = imp.open_staging(tdb, run_id)
sq = box(77.20, 28.60, 77.21, 28.61)
fid = repo.insert_feature(st, "localities", run_id, source_feature_id="A1", geometry=sq, name="Alpha Nagar",
                          geom_kind="polygon", attributes={"tag": "x"})
row = st.execute("SELECT * FROM localities WHERE fid = ?", (fid,)).fetchone()
check("T1: feature ID is deterministic <source_id>:<source_feature_id>", row["feature_id"] == "synthetic:A1")
check("T2: bbox, geometry type, validity and source CRS stored",
      (row["minx"], row["miny"], row["maxx"], row["maxy"]) == (77.20, 28.60, 77.21, 28.61)
      and row["geom_type"] == "Polygon" and row["geom_valid"] == 1 and row["src_crs"] == "EPSG:4326")
check("T3: RTree entry added by trigger",
      st.execute("SELECT COUNT(*) FROM localities_rtree WHERE id = ?", (fid,)).fetchone()[0] == 1)
st.execute("UPDATE localities SET minx = 77.0 WHERE fid = ?", (fid,))
check("T4: RTree entry follows a bbox update",
      abs(st.execute("SELECT minx FROM localities_rtree WHERE id = ?", (fid,)).fetchone()[0] - 77.0) < 1e-4)
st.execute("UPDATE localities SET minx = 77.20 WHERE fid = ?", (fid,))
nid = repo.insert_name(st, run_id, "localities", "synthetic:A1", "Alpha Nagar")
check("T5: FTS5 entry added by trigger",
      st.execute("SELECT COUNT(*) FROM names_fts WHERE names_fts MATCH '\"alpha\"'").fetchone()[0] == 1)
st.execute("DELETE FROM alternate_names WHERE name_id = ?", (nid,))
check("T6: FTS5 entry removed by trigger",
      st.execute("SELECT COUNT(*) FROM names_fts WHERE names_fts MATCH '\"alpha\"'").fetchone()[0] == 0)
fid2 = repo.insert_feature(st, "roads", run_id, source_feature_id="R1",
                           geometry=LineString([(77.2, 28.6), (77.3, 28.7)]), name="Ring Road")
st.execute("DELETE FROM roads WHERE fid = ?", (fid2,))
check("T7: RTree entry removed when the feature is deleted",
      st.execute("SELECT COUNT(*) FROM roads_rtree").fetchone()[0] == 0)
check("T8: a feature without a source ID is refused (no invented identifiers)",
      isinstance(raises(lambda: repo.insert_feature(st, "localities", run_id, source_feature_id="", geometry=sq)),
                 db.GisDatabaseError))
check("T9: coordinates outside WGS84 range are refused (wrong CRS)",
      isinstance(raises(lambda: repo.insert_feature(st, "localities", run_id, source_feature_id="B",
                                                    geometry=box(500000, 3100000, 500100, 3100100))),
                 gh.GeometryError))
utm_sq = box(500000, 3160000, 501000, 3161000)          # metres, EPSG:32643 (Delhi zone)
fid3 = repo.insert_feature(st, "localities", run_id, source_feature_id="U1", geometry=utm_sq,
                           src_crs="EPSG:32643", name="Projected")
r3 = st.execute("SELECT * FROM localities WHERE fid = ?", (fid3,)).fetchone()
check("T10: projected input converted to WGS84, original CRS recorded",
      r3["src_crs"] == "EPSG:32643" and 74.9 < r3["minx"] < 75.1 and 28.5 < r3["miny"] < 28.6)
bow = Polygon([(77.0, 28.0), (77.1, 28.1), (77.1, 28.0), (77.0, 28.1)])
fid4 = repo.insert_feature(st, "localities", run_id, source_feature_id="BOW", geometry=bow)
check("T11: invalid geometry stored unchanged and flagged geom_valid = 0",
      st.execute("SELECT geom_valid FROM localities WHERE fid = ?", (fid4,)).fetchone()[0] == 0
      and gh.from_wkb(st.execute("SELECT geom_wkb FROM localities WHERE fid = ?", (fid4,)).fetchone()[0]).equals(bow))

# Constraints
c1 = raises(lambda: repo.insert_feature(st, "post_offices", run_id, source_feature_id="PO1",
                                        geometry=sq, pincode="110001", coord_status="VALID"), sqlite3.IntegrityError)
check("C1: a post office must be a point", isinstance(c1, sqlite3.IntegrityError))
repo.insert_feature(st, "post_offices", run_id, source_feature_id="PO2", geometry=Point(77.2, 28.6),
                    pincode="110001", coord_status="VALID")
c2 = raises(lambda: repo.insert_feature(st, "postal_codes", run_id, source_feature_id="PIN1", geometry=sq,
                                        pincode="110001"), sqlite3.IntegrityError)
check("C2: a PIN code cannot get a geometry without an official boundary source", isinstance(c2, sqlite3.IntegrityError))
repo.insert_feature(st, "postal_codes", run_id, source_feature_id="PIN2", pincode="110002")
check("C3: a PIN code without geometry defaults to NO_OFFICIAL_BOUNDARY",
      st.execute("SELECT boundary_status FROM postal_codes WHERE source_feature_id='PIN2'").fetchone()[0]
      == "NO_OFFICIAL_BOUNDARY")
c4 = raises(lambda: repo.insert_relationship(st, run_id, "localities", "synthetic:A1", "admin_units", "x:1",
                                             "WITHIN", "NEAREST", "HIGH", 300.0), sqlite3.IntegrityError)
check("C4: a nearest-locality relationship cannot be more than LOW confidence", isinstance(c4, sqlite3.IntegrityError))
repo.insert_relationship(st, run_id, "localities", "synthetic:A1", "admin_units", "x:1", "WITHIN", "NEAREST", "LOW", 300.0)
c5 = raises(lambda: repo.insert_feature(st, "admin_units", run_id, source_feature_id="Z", level="galaxy"),
            sqlite3.IntegrityError)
check("C5: admin level must be one of the approved levels", isinstance(c5, sqlite3.IntegrityError))
repo.insert_feature(st, "admin_units", run_id, source_feature_id="D1", level="district", geometry=sq,
                    name="Synthetic District")
check("C6: admin unit without a parent is allowed (missing levels are not forced)",
      st.execute("SELECT parent_feature_id FROM admin_units WHERE source_feature_id='D1'").fetchone()[0] is None)
c7 = raises(lambda: st.execute("INSERT INTO localities (feature_id, run_id, source_feature_id, imported_at) "
                               "VALUES ('x', 9999, 'x', 'now')"), sqlite3.IntegrityError)
check("C7: a feature must belong to an existing run (foreign key)", isinstance(c7, sqlite3.IntegrityError))
check("C8: a repaired geometry is only produced on request and is valid", gh.repaired(bow).is_valid)
st.close()

# ── Integrity report detects a broken RTree ───────────────────
st = imp.open_staging(tdb, run_id)
st.execute("DELETE FROM localities_rtree WHERE id = ?", (fid,))
rep = db.integrity_report(st)
check("I1: integrity report detects an RTree out of step with its table",
      not rep["ok"] and "localities" in rep["rtree_mismatch"], rep)
st.execute("INSERT INTO localities_rtree VALUES (?, 77.20, 77.21, 28.60, 28.61)", (fid,))
check("I2: integrity report is ok again once repaired", db.integrity_report(st)["ok"])
st.close()

# ── Backup, prune, restore ───────────────────────────────────
b = db.backup_database(path, "unit")
check("B1: backup created inside <GIS>\\backups, integrity ok, checksum recorded",
      os.path.dirname(b["path"]) == cfg.subdir("backups") and b["integrity"] == "ok" and len(b["sha256"]) == 64)
for i in range(cfg.BACKUP_KEEP + 3):
    db.backup_database(path, f"bulk{i}")
kept = [f for f in os.listdir(cfg.subdir("backups")) if f.startswith("jarvis_gis_")]
check("B2: only the newest backups are kept", len(kept) == cfg.BACKUP_KEEP, len(kept))
rw = db.connect(path)
rw.execute("INSERT INTO gis_metadata VALUES ('scratch', 'x')")
rw.close()
last = db.backup_database(path, "before_restore_test")
rw = db.connect(path)
rw.execute("UPDATE gis_metadata SET value = 'changed' WHERE key = 'scratch'")
rw.close()
rep = db.restore_from_backup(last["path"], path)
ro = db.open_readonly(path)
check("B3: restore brings back the backed-up content and passes integrity",
      rep["ok"] and db.get_meta(ro, "scratch") == "x")
ro.close()
check("B4: restore refuses to write over a protected database",
      isinstance(raises(lambda: db.restore_from_backup(last["path"], os.path.join(ROOT, "jarvis_maps.db"))),
                 cfg.GisPathError))

# ── Geometry and CRS helpers ─────────────────────────────────
check("G1: Delhi is in UTM zone 43N (EPSG:32643)", ct.utm_epsg_for(77.2, 28.6) == 32643)
area = ct.geodesic_area_m2(box(77.20, 28.60, 77.21, 28.61))
check("G2: geodesic area of a 0.01° square at Delhi ≈ 1.09 km²", 1.05e6 < area < 1.12e6, area)
d = ct.geodesic_distance_m(77.2, 28.6, 77.3, 28.6)
check("G3: geodesic distance of 0.1° longitude at 28.6°N ≈ 9.78 km", 9700 < d < 9850, d)
back = ct.transform(ct.transform(Point(77.2, 28.6), "EPSG:4326", "EPSG:32643"), "EPSG:32643", "EPSG:4326")
check("G4: WGS84 -> UTM -> WGS84 round trip within 1e-9°", abs(back.x - 77.2) < 1e-9 and abs(back.y - 28.6) < 1e-9)
g = gh.from_wkb(gh.to_wkb(sq))
check("G5: WKB round trip is exact", g.equals_exact(sq, 0))
check("G6: FTS query quoting neutralises FTS syntax",
      gs.fts_query('Lajpat nagar-II OR "x" NEAR(') == '"Lajpat"* "nagar"* "II"* "OR"* "x"* "NEAR"*')

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
