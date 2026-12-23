"""
test_gis_activation.py
----------------------
GIS P1: import-run lifecycle - staging, validation, activation, supersession, rollback,
failure injection (live data unchanged), gates (licence, test data, tampered staging),
purge, backups, spatial queries and name search over active runs only.
Runs in a temporary JARVIS_GIS_DIR with synthetic squares in a database of role 'test'
(no geographical data; nothing is written to the real GIS folder).
Run: python tests/test_gis_activation.py
"""
import json
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
TMP = tempfile.mkdtemp(prefix="gis_act_test_")
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "GIS")

from shapely.geometry import box  # noqa: E402

from utils.gis import gis_config as cfg  # noqa: E402
from utils.gis import gis_database as db  # noqa: E402
from utils.gis import gis_importer as imp  # noqa: E402
from utils.gis import gis_repository as repo  # noqa: E402
from utils.gis import gis_search as gs  # noqa: E402
from utils.gis import spatial_engine as se  # noqa: E402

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


def logical_content(path):
    """Every table's rows (except the run table's bookkeeping), as a comparable value."""
    c = db.open_readonly(path)
    try:
        out = {}
        for t in db.RUN_DATA_TABLES:
            out[t] = [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1")]
        out["runs_status"] = [tuple(r) for r in c.execute(
            "SELECT run_id, status, superseded_by FROM dataset_import_runs ORDER BY run_id")]
        return out
    finally:
        c.close()


def status(path, run_id):
    c = db.open_readonly(path)
    try:
        return c.execute("SELECT status FROM dataset_import_runs WHERE run_id = ?", (run_id,)).fetchone()[0]
    finally:
        c.close()


def stage(path, version, names, is_test=True, kind="localities", scope="TEST", offset=0.0):
    rid = imp.create_run(path, source_id="synthetic", dataset_kind=kind, coverage_scope=scope,
                         source_version=version, source_url="https://example.invalid/",
                         original_crs="EPSG:4326", is_test=is_test, rules={"note": "synthetic"})
    st = imp.open_staging(path, rid)
    st.execute("BEGIN")
    for i, n in enumerate(names):
        x = 77.0 + offset + i * 0.02
        repo.insert_feature(st, "localities", rid, source_feature_id=f"L{i}", geometry=box(x, 28.5, x + 0.01, 28.51),
                            name=n, geom_kind="polygon")
        repo.insert_name(st, rid, "localities", f"synthetic:L{i}", n)
    repo.add_quality_issue(st, rid, "INFO", "synthetic_note", detail={"v": version})
    st.execute("COMMIT")
    st.close()
    return rid


cfg.ensure_dirs()
DB = os.path.join(cfg.gis_dir(), "activation_test.db")
db.create_database(DB, db.ROLE_TEST)
imp.register_source(DB, {"source_id": "synthetic", "name": "Synthetic squares", "url": "https://example.invalid/",
                         "licence_name": "test-only", "licence_url": "https://example.invalid/licence",
                         "attribution": "test"})

# ── Gate: licence must be verified ───────────────────────────
r1 = stage(DB, "v1", ["Alpha Nagar", "Beta Vihar"])
check("L1: new run is STAGING with its own staging database",
      status(DB, r1) == "STAGING" and os.path.isfile(imp.staging_path_for(r1)))
counts = imp.finalize_staging(DB, r1)
check("L2: finalize marks VALIDATED and counts rows per table",
      status(DB, r1) == "VALIDATED" and counts["localities"] == 2 and counts["alternate_names"] == 2
      and counts["quality_issues"] == 1, counts)
before = logical_content(DB)
e = raises(lambda: imp.activate_run(DB, r1), imp.GisImportError)
check("L3: activation refused while the source licence is unverified",
      e is not None and "licence" in str(e) and logical_content(DB) == before)
check("L4: a refused activation leaves the run VALIDATED", status(DB, r1) == "VALIDATED")
bad_names = ["<your name>", "", "   ", "Your Name", "unknown", "[name]", "x", "'your name'"]
refused = [n for n in bad_names
           if isinstance(raises(lambda n=n: imp.verify_source_licence(DB, "synthetic", n), imp.GisImportError),
                         imp.GisImportError)]
ro = db.open_readonly(DB)
still_unverified = ro.execute("SELECT licence_verified FROM feature_sources WHERE source_id='synthetic'").fetchone()[0] == 0
ro.close()
check("L5: placeholder or blank verifier names are refused and nothing is recorded",
      refused == bad_names and still_unverified, set(bad_names) - set(refused))
check("L6: real names (with spaces collapsed) are accepted by the check",
      imp.check_verifier_name("  Asha   Verma ") == "Asha Verma" and imp.check_verifier_name("unit test") == "unit test")
imp.verify_source_licence(DB, "synthetic", "unit test")

# ── Activation ───────────────────────────────────────────────
res1 = imp.activate_run(DB, r1)
check("A1: run 1 ACTIVE, nothing replaced, integrity ok",
      status(DB, r1) == "ACTIVE" and res1["replaced_run_id"] is None and res1["integrity"]["ok"])
check("A2: a verified backup was taken before activation and recorded on the run",
      os.path.isfile(res1["backup"]["path"]) and res1["backup"]["integrity"] == "ok")
ro = db.open_readonly(DB)
check("A3: active view shows run 1 rows with source, version, attribution and licence",
      [(r["name"], r["source_version"], r["attribution"], r["licence_name"])
       for r in ro.execute("SELECT * FROM active_localities ORDER BY name")]
      == [("Alpha Nagar", "v1", "test", "test-only"), ("Beta Vihar", "v1", "test", "test-only")])
hits = se.features_containing_point(ro, "localities", 77.005, 28.505)
check("A4: RTree + exact point-in-polygon finds Alpha Nagar only",
      [h["name"] for h in hits] == ["Alpha Nagar"], hits)
check("A5: a point in the gap between squares finds nothing",
      se.features_containing_point(ro, "localities", 77.015, 28.505) == [])
check("A6: bbox query returns both squares",
      sorted(h["name"] for h in se.features_intersecting_bbox(ro, "localities", 76.9, 28.4, 77.1, 28.6))
      == ["Alpha Nagar", "Beta Vihar"])
check("A7: FTS5 search (prefix, case-insensitive) finds active names",
      [h["name"] for h in gs.search_names(ro, "alpha")] == ["Alpha Nagar"]
      and [h["name"] for h in gs.search_names(ro, "VIH")] == ["Beta Vihar"])
check("A8: live database integrity report ok (RTree and FTS5 in step)", db.integrity_report(ro)["ok"])
ro.close()
check("A9: an ACTIVE run cannot be activated again",
      isinstance(raises(lambda: imp.activate_run(DB, r1), imp.GisImportError), imp.GisImportError))

# ── Supersession ─────────────────────────────────────────────
r2 = stage(DB, "v2", ["Alpha Nagar Extension", "Gamma Enclave", "Delta Puri"], offset=0.001)
imp.finalize_staging(DB, r2)
res2 = imp.activate_run(DB, r2)
ro = db.open_readonly(DB)
active_names = sorted(r["name"] for r in ro.execute("SELECT name FROM active_localities"))
check("U1: run 2 ACTIVE, run 1 SUPERSEDED by run 2",
      status(DB, r2) == "ACTIVE" and status(DB, r1) == "SUPERSEDED" and res2["replaced_run_id"] == r1)
check("U2: only run 2 rows are visible; run 1 rows are kept but inactive",
      active_names == ["Alpha Nagar Extension", "Delta Puri", "Gamma Enclave"]
      and ro.execute("SELECT COUNT(*) FROM localities WHERE run_id = ?", (r1,)).fetchone()[0] == 2)
check("U3: search and spatial queries ignore superseded rows",
      [h["name"] for h in gs.search_names(ro, "Beta")] == []
      and [h["name"] for h in se.features_containing_point(ro, "localities", 77.0055, 28.505)] == ["Alpha Nagar Extension"])
check("U4: the database never holds two ACTIVE runs for one dataset kind and scope",
      ro.execute("SELECT COUNT(*) FROM dataset_import_runs WHERE status='ACTIVE' AND dataset_kind='localities' "
                 "AND coverage_scope='TEST'").fetchone()[0] == 1)
ro.close()
rw = db.connect(DB)
e = raises(lambda: rw.execute(f"UPDATE dataset_import_runs SET status='ACTIVE' WHERE run_id={r1}"), sqlite3.IntegrityError)
rw.close()
check("U5: the unique index refuses a second ACTIVE run even through direct SQL", isinstance(e, sqlite3.IntegrityError))

# ── Failure injection during activation ──────────────────────
r3 = stage(DB, "v3", ["Epsilon Garden", "Zeta Colony"])
imp.finalize_staging(DB, r3)
before = logical_content(DB)


def boom(table):
    if table == "alternate_names":
        raise RuntimeError("injected failure after copying features")


imp._FAULT_HOOK = boom
e = raises(lambda: imp.activate_run(DB, r3), imp.GisImportError)
imp._FAULT_HOOK = None
after = logical_content(DB)
check("F1: a failure in the middle of activation is reported", e is not None and "injected" in str(e), e)
before_wo_r3 = {k: v for k, v in before.items() if k != "runs_status"}
after_wo_r3 = {k: v for k, v in after.items() if k != "runs_status"}
check("F2: live data is unchanged after the failed activation (no partial rows)", before_wo_r3 == after_wo_r3)
check("F3: run 2 is still the ACTIVE run; run 3 is FAILED with the error recorded",
      status(DB, r2) == "ACTIVE" and status(DB, r3) == "FAILED")
ro = db.open_readonly(DB)
err = ro.execute("SELECT error FROM dataset_import_runs WHERE run_id = ?", (r3,)).fetchone()[0]
check("F4: the failure message says the activation was rolled back", "rolled back" in (err or ""), err)
check("F5: integrity ok after the failed activation", db.integrity_report(ro)["ok"])
ro.close()

# ── Tampered staging is refused ──────────────────────────────
r4 = stage(DB, "v4", ["Eta Bagh"])
imp.finalize_staging(DB, r4)
sp = imp.staging_path_for(r4)
tamper = sqlite3.connect(sp)
tamper.execute("UPDATE localities SET name = 'Tampered' WHERE run_id = ?", (r4,))
tamper.commit()
tamper.close()
before = logical_content(DB)
e = raises(lambda: imp.activate_run(DB, r4), imp.GisImportError)
check("X1: a staging database changed after validation is refused",
      e is not None and "changed after validation" in str(e) and logical_content(DB) == before)

# ── Staging rows that belong to another run fail validation ──
r5 = stage(DB, "v5", ["Theta Marg"])
st = imp.open_staging(DB, r5)
st.execute("INSERT INTO dataset_import_runs (run_id, source_id, dataset_kind, coverage_scope, source_version, "
           "source_url, original_crs, created_at, status) VALUES (999, 'synthetic', 'localities', 'TEST', 'x', "
           "'x', 'EPSG:4326', 'now', 'STAGING')")
st.execute("INSERT INTO localities (feature_id, run_id, source_feature_id, imported_at) VALUES ('synthetic:X', 999, 'X', 'now')")
st.close()
e = raises(lambda: imp.finalize_staging(DB, r5), imp.GisImportError)
check("X2: staging with rows of another run fails validation and the run is FAILED",
      e is not None and status(DB, r5) == "FAILED")
r6 = imp.create_run(DB, source_id="synthetic", dataset_kind="localities", coverage_scope="TEST",
                    source_version="v6", source_url="https://example.invalid/", original_crs="EPSG:4326", is_test=True)
check("X3: an empty staging database fails validation",
      isinstance(raises(lambda: imp.finalize_staging(DB, r6), imp.GisImportError), imp.GisImportError)
      and status(DB, r6) == "FAILED")
check("X4: rows cannot be added to a run that is no longer STAGING",
      isinstance(raises(lambda: imp.open_staging(DB, r2), imp.GisImportError), imp.GisImportError))

# ── Rollback ─────────────────────────────────────────────────
e = raises(lambda: imp.rollback_run(DB, r2, ""), imp.GisImportError)
check("R1: a rollback needs a reason", e is not None)
rb = imp.rollback_run(DB, r2, "unit test rollback")
ro = db.open_readonly(DB)
check("R2: rollback marks run 2 ROLLED_BACK and re-activates run 1",
      status(DB, r2) == "ROLLED_BACK" and status(DB, r1) == "ACTIVE" and rb["reactivated_run_id"] == r1)
check("R3: run 1 rows are visible again, run 2 rows hidden, search follows",
      sorted(r["name"] for r in ro.execute("SELECT name FROM active_localities")) == ["Alpha Nagar", "Beta Vihar"]
      and [h["name"] for h in gs.search_names(ro, "Gamma")] == []
      and [h["name"] for h in gs.search_names(ro, "Beta")] == ["Beta Vihar"])
check("R4: a backup was taken before the rollback; integrity ok",
      os.path.isfile(rb["backup"]["path"]) and rb["integrity"]["ok"])
ro.close()
rb1 = imp.rollback_run(DB, r1, "roll back the first run too")
ro = db.open_readonly(DB)
check("R5: rolling back the first run leaves no active run (nothing invented)",
      rb1["reactivated_run_id"] is None and repo.count_active(ro, "localities") == 0)
ro.close()
check("R6: only ACTIVE runs can be rolled back",
      isinstance(raises(lambda: imp.rollback_run(DB, r1, "again"), imp.GisImportError), imp.GisImportError))

# ── Re-activation path after rollback, then purge ────────────
r7 = stage(DB, "v7", ["Iota Kunj"])
imp.finalize_staging(DB, r7)
imp.activate_run(DB, r7)
check("Q1: a new run activates cleanly after rollbacks", status(DB, r7) == "ACTIVE")
check("Q2: the ACTIVE run cannot be purged",
      isinstance(raises(lambda: imp.purge_run(DB, r7), imp.GisImportError), imp.GisImportError))
deleted = imp.purge_run(DB, r2)
ro = db.open_readonly(DB)
check("Q3: purging a rolled-back run deletes its rows, RTree and FTS entries; the run record stays",
      deleted["localities"] == 3 and ro.execute("SELECT COUNT(*) FROM localities WHERE run_id = ?", (r2,)).fetchone()[0] == 0
      and db.integrity_report(ro)["ok"]
      and "purged_at" in json.loads(ro.execute("SELECT report_json FROM dataset_import_runs WHERE run_id = ?",
                                               (r2,)).fetchone()[0]))
ro.close()
r8 = stage(DB, "v8", ["Kappa Nagar"])
imp.finalize_staging(DB, r8)
imp.activate_run(DB, r8)
check("Q4: the run a live run replaced (its rollback target) cannot be purged",
      isinstance(raises(lambda: imp.purge_run(DB, r7), imp.GisImportError), imp.GisImportError))

# ── Different dataset kinds / scopes are independent ─────────
r9 = stage(DB, "v9", ["Lambda Sector"], scope="TEST2")
imp.finalize_staging(DB, r9)
imp.activate_run(DB, r9)
check("K1: activating another coverage scope leaves the first scope's run ACTIVE",
      status(DB, r8) == "ACTIVE" and status(DB, r9) == "ACTIVE")

# ── Post-activation integrity failure restores the backup ────
r10 = stage(DB, "v10", ["Mu Vihar"])
imp.finalize_staging(DB, r10)
before = logical_content(DB)
_real_integrity = db.integrity_report


def failing_quick_check(conn, quick=False):
    rep = _real_integrity(conn, quick=quick)
    if quick:
        rep = dict(rep, ok=False, simulated="post-activation corruption")
    return rep


db.integrity_report = failing_quick_check
e = raises(lambda: imp.activate_run(DB, r10), imp.GisImportError)
db.integrity_report = _real_integrity
after = logical_content(DB)
check("F6: a failed integrity check after activation restores the pre-activation backup",
      e is not None and "restored from backup" in str(e)
      and {k: v for k, v in after.items() if k != "runs_status"} == {k: v for k, v in before.items() if k != "runs_status"})
check("F7: after the restore the previous run is ACTIVE again and the new run is FAILED",
      status(DB, r8) == "ACTIVE" and status(DB, r10) == "FAILED")

# ── Production database: test runs can never be activated ────
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "PRODLIKE")
cfg.ensure_dirs()
PROD = db.init_production_database()
imp.register_source(PROD, {"source_id": "synthetic", "name": "Synthetic squares", "url": "https://example.invalid/",
                           "licence_name": "test-only", "attribution": "test"})
imp.verify_source_licence(PROD, "synthetic", "unit test")
rp = stage(PROD, "p1", ["Must Not Activate"], is_test=True)
imp.finalize_staging(PROD, rp)
e = raises(lambda: imp.activate_run(PROD, rp), imp.GisImportError)
ro = db.open_readonly(PROD)
check("D1: a test run is refused in a production-role database",
      e is not None and "test data" in str(e) and repo.count_active(ro, "localities") == 0)
ro.close()
imp.register_source(PROD, {"source_id": "synthetic", "name": "Synthetic squares", "url": "https://example.invalid/",
                           "licence_name": "changed-licence", "attribution": "test"})
ro = db.open_readonly(PROD)
check("D2: changing a source's licence resets its verification",
      ro.execute("SELECT licence_verified FROM feature_sources WHERE source_id='synthetic'").fetchone()[0] == 0)
ro.close()

# ── Audit log ────────────────────────────────────────────────
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "GIS")
log = os.path.join(cfg.subdir("logs"), "gis_activity.jsonl")
events = [json.loads(line)["event"] for line in open(log, encoding="utf-8")]
check("Z1: every action is in the audit log",
      {"source_registered", "licence_verified", "run_created", "run_validated", "run_activated",
       "activation_rolled_back", "run_failed", "run_rolled_back", "run_purged"} <= set(events), set(events))
check("Z2: registry file loads and every source starts with licence_verified = false",
      all(not s["licence_verified"] for s in imp.load_source_registry()["sources"]))
reg = imp.load_source_registry()
sel = [s["source_id"] for s in reg["sources"] if s.get("selected_for_pilot")]
check("Z3: registry is approved, with Google Open Buildings the only building source selected",
      reg["approval_status"] == "APPROVED" and reg["pilot_selections"]["buildings"] == "google_open_buildings"
      and sel == ["google_open_buildings"], (reg["approval_status"], sel))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
