"""
test_gis_validator.py
---------------------
GIS P2: every administrative-unit validation rule, on synthetic squares in a temporary
test database (no geographical data). Each scenario is staged as its own run.
Run: python tests/test_gis_validator.py
"""
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
TMP = tempfile.mkdtemp(prefix="gis_val_test_")
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "GIS")

from shapely.geometry import Point, Polygon, box  # noqa: E402

from utils.gis import gis_config as cfg  # noqa: E402
from utils.gis import gis_database as db  # noqa: E402
from utils.gis import gis_importer as imp  # noqa: E402
from utils.gis import gis_repository as repo  # noqa: E402
from utils.gis import gis_validator as val  # noqa: E402
from utils.gis import gis_deduplication as dd  # noqa: E402

results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + label + ("" if cond else f"  -> {detail}"))


cfg.ensure_dirs()
DB = os.path.join(cfg.gis_dir(), "validator_test.db")
db.create_database(DB, db.ROLE_TEST)
imp.register_source(DB, {"source_id": "syn", "name": "Synthetic", "url": "https://example.invalid/",
                         "licence_name": "test-only", "attribution": "test"})

REF = box(77.0, 28.0, 77.2, 28.1)                  # reference outline
WEST, EAST = box(77.0, 28.0, 77.1, 28.1), box(77.1, 28.0, 77.2, 28.1)
STATE = ("S", None, "union_territory", "State", None)


def run_scenario(units, **kw):
    """units: (sfid, geometry, level, name, parent_sfid[, state_code]). Returns (report, issue rows)."""
    rid = imp.create_run(DB, source_id="syn", dataset_kind="admin", coverage_scope="T",
                         source_version="v", source_url="https://example.invalid/", original_crs="EPSG:4326",
                         is_test=True)
    st = imp.open_staging(DB, rid)
    st.execute("BEGIN")
    for u in units:
        sfid, geom, level, name, parent = u[:5]
        sc = u[5] if len(u) > 5 else "TT"
        repo.insert_feature(st, "admin_units", rid, source_feature_id=sfid, geometry=geom, level=level, name=name,
                            parent_feature_id=f"syn:{parent}" if parent else None, state_code=sc)
    kw.setdefault("expected_state_code", "TT")
    kw.setdefault("reference_outline", REF)
    rep = val.validate_admin_run(st, rid, **kw)
    st.execute("COMMIT")
    issues = [dict(r) for r in st.execute("SELECT * FROM quality_issues WHERE run_id = ?", (rid,))]
    st.close()
    return rep, issues


def rules(rep, severity=None):
    return sorted(f["rule"] for f in rep["findings"] if severity is None or f["severity"] == severity)


clean = [STATE, ("W", WEST, "district", "West", "S"), ("E", EAST, "district", "East", "S")]
rep, issues = run_scenario(clean, reference_names={"district": ["West", "East"]})
check("V1: a clean set passes with no errors or warnings",
      rep["passed"] and rep["counts"]["ERROR"] == 0 and rep["counts"]["WARNING"] == 0, rep["findings"])
check("V2: coverage 100%, no overlap, names all matched",
      rep["checks"]["coverage_of_reference_district"] == 1.0 and rep["checks"]["max_pairwise_overlap"] == 0.0
      and rep["checks"]["reference_names_district"]["missing"] == [])
check("V3: a unit at a level without required geometry is only noted (INFO)",
      rules(rep, "INFO") == ["geometry_not_imported"])
check("V4: every finding is written to quality_issues", len(issues) == len(rep["findings"]))

rep, _ = run_scenario([STATE, ("W", WEST, "district", "", "S"), ("E", EAST, "district", "East", "S", "XX")])
check("A1: missing name and wrong state code are errors",
      {"name_missing", "state_code_mismatch"} <= set(rules(rep, "ERROR")) and not rep["passed"])

bow = Polygon([(77.1, 28.0), (77.2, 28.1), (77.2, 28.0), (77.1, 28.1)])
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("E", bow, "district", "East", "S")])
check("G1: an invalid geometry is an error (not repaired)", "geometry_invalid" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", None, "district", "West", "S"), ("E", EAST, "district", "East", "S")])
check("G2: a district without geometry is an error", "geometry_missing" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("P", Point(77.15, 28.05), "district", "Pt", "S")])
check("G3: a point admin unit is an error", "geometry_not_polygonal" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("X", box(60.0, 20.0, 60.1, 20.1), "district", "Far", "S")])
check("G4: a unit outside the India bounding box is an error", "outside_india_bbox" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("E", EAST, "district", "East", "S"),
                       ("T", box(77.05, 28.05, 77.0501, 28.0501), "ward", "Tiny", "W")])
check("G5: a suspiciously small unit is a warning", "area_very_small" in rules(rep, "WARNING"))

rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "NOPE"), ("E", EAST, "district", "East", "S")])
check("H1: a parent that is not in the run is an error", "parent_not_in_run" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("E", EAST, "district", "East", "W")])
check("H2: a parent at the same level is an error", "parent_level_not_above_child" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("E", EAST, "district", "East", "S"),
                       ("V", box(77.15, 28.02, 77.17, 28.04), "village", "Village", "W")])
check("H3: a child outside its parent's geometry is an error", "outside_parent" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("E", box(77.15, 28.0, 77.25, 28.1), "district", "East", "S")])
check("H4: a unit half outside the reference outline is an error", "outside_reference_outline" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("E", box(77.1, 28.0, 77.202, 28.1), "district", "East", "S")])   # ~98% inside
check("H5: a unit very slightly outside the reference is a warning",
      "partly_outside_reference_outline" in rules(rep, "WARNING") and rep["passed"])
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S")])
check("H6: incomplete coverage of the reference is a warning (missing units are not invented)",
      "incomplete_coverage" in rules(rep, "WARNING") and rep["passed"] and rep["units"] == 2)
rep, _ = run_scenario([STATE, ("W", None, "district", "West", None)], reference_outline=None)
check("H7: a district without a parent is noted, never given one", "parent_not_set" in rules(rep, "INFO"))

rep, _ = run_scenario([STATE, ("W", box(77.0, 28.0, 77.15, 28.1), "district", "West", "S"),
                       ("E", EAST, "district", "East", "S")])
check("O1: a large overlap between districts is an error", "units_overlap" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", box(77.0, 28.0, 77.1005, 28.1), "district", "West", "S"),
                       ("E", EAST, "district", "East", "S")])
check("O2: a sliver overlap is a warning", "units_overlap_slightly" in rules(rep, "WARNING") and rep["passed"])

rep, _ = run_scenario(clean, reference_names={"district": ["West", "North"]})
check("N1: official names missing / not in the list are warnings, never renamed",
      rules(rep, "WARNING") == ["name_not_in_official_list", "official_name_missing"]
      and rep["checks"]["reference_names_district"]["missing"] == ["North"])

rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("E", EAST, "district", "West", "S")])
check("D1: same name, separate places -> warning only (identical names can be different places)",
      "duplicate_same_name_separate" in rules(rep, "WARNING") and "duplicate_same_name_overlapping" not in rules(rep))
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("W2", box(77.0, 28.0, 77.09, 28.1), "district", "West", "S")])
check("D2: same name and overlapping -> duplicate error", "duplicate_same_name_overlapping" in rules(rep, "ERROR"))
rep, _ = run_scenario([STATE, ("W", WEST, "district", "West", "S"), ("W2", box(77.0, 28.0, 77.099, 28.1), "district", "Paschim", "S")])
check("D3: different names, nearly identical geometry -> duplicate error", "duplicate_same_geometry" in rules(rep, "ERROR"))
check("D4: name comparison reuses the Area Explorer key (spelling variants match)",
      dd.find_duplicates([{"feature_id": "a", "source_feature_id": "1", "name": "Mahaveer Nagar", "level": "x", "geom": WEST},
                          {"feature_id": "b", "source_feature_id": "2", "name": "Mahavir Nagar", "level": "x", "geom": WEST}])[0]["kind"]
      == "SAME_NAME_OVERLAPPING")
check("D5: the same source ID twice is a duplicate",
      dd.find_duplicates([{"feature_id": "a", "source_feature_id": "1", "name": "A", "level": "x", "geom": None},
                          {"feature_id": "b", "source_feature_id": "1", "name": "B", "level": "y", "geom": None}])[0]["kind"]
      == "SAME_SOURCE_ID")
rep, _ = run_scenario([])
check("E1: a run without admin units fails", "no_admin_units" in rules(rep, "ERROR"))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
