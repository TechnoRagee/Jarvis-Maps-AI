"""
gis_importer.py
---------------
Source registry, import runs, staging, activation, rollback and purge.

Run lifecycle
  create_run()        STAGING     run recorded in the live DB; empty staging\\run_<id>.db created
  (importer writes rows into the staging DB only; dataset readers come in P2)
  finalize_staging()  VALIDATED   staging checked (integrity, every row belongs to the run),
                                  checksum of the staging file recorded
  activate_run()      ACTIVE      backup of the live DB, then in ONE transaction: rows copied
                                  from staging, the previous active run of the same dataset kind
                                  and coverage scope marked SUPERSEDED, this run marked ACTIVE.
                                  Integrity checked afterwards; restored from the backup if not.
                                  Any error rolls the transaction back: the live data is unchanged
                                  and the run is marked FAILED with the error.
  rollback_run()      ROLLED_BACK the previous run (if any) becomes ACTIVE again, after a backup.
  purge_run()         rows of an inactive run deleted (run record kept), after a backup.

Gates on activation
  - the source's licence must be verified by a person (verify_source_licence);
  - in the production database a run marked is_test can never be activated;
  - the staging file must be byte-identical to the one that was validated.

Every action is appended to logs\\gis_activity.jsonl.
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Any, Callable, Dict, List, Optional

from utils.gis import gis_config as cfg
from utils.gis import gis_database as db

REGISTRY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sources", "delhi_source_registry.json")

# Test hook: called after each table is copied during activation (used to inject failures).
_FAULT_HOOK: Optional[Callable[[str], None]] = None


class GisImportError(Exception):
    pass


# ─────────────────────────────────────────────────────────────
#  AUDIT LOG
# ─────────────────────────────────────────────────────────────

def _log(event: str, **data: Any) -> None:
    cfg.ensure_dirs()
    path = cfg.assert_writable(os.path.join(cfg.subdir("logs"), "gis_activity.jsonl"))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": db.utc_now(), "event": event, **data}, ensure_ascii=False, default=str) + "\n")


# ─────────────────────────────────────────────────────────────
#  SOURCES
# ─────────────────────────────────────────────────────────────

def load_source_registry(path: str = REGISTRY_FILE) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


_SOURCE_FIELDS = ("name", "publisher", "url", "licence_name", "licence_url", "attribution",
                  "terms_checked_at", "notes")


def register_source(db_path: str, source: Dict[str, Any]) -> None:
    """Adds or updates a source. Never marks a licence as verified; a licence change resets it."""
    missing = [k for k in ("source_id", "name", "url", "licence_name", "attribution") if not source.get(k)]
    if missing:
        raise GisImportError(f"Source is missing {missing}")
    conn = db.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT licence_name, licence_url FROM feature_sources WHERE source_id = ?",
                           (source["source_id"],)).fetchone()
        vals = [source.get(k) for k in _SOURCE_FIELDS]
        if old is None:
            conn.execute(
                f"INSERT INTO feature_sources (source_id, {', '.join(_SOURCE_FIELDS)}, created_at) "
                f"VALUES (?, {', '.join('?' for _ in _SOURCE_FIELDS)}, ?)",
                [source["source_id"], *vals, db.utc_now()])
        else:
            licence_changed = (old[0], old[1]) != (source.get("licence_name"), source.get("licence_url"))
            conn.execute(
                f"UPDATE feature_sources SET {', '.join(k + ' = ?' for k in _SOURCE_FIELDS)} WHERE source_id = ?",
                [*vals, source["source_id"]])
            if licence_changed:
                conn.execute("UPDATE feature_sources SET licence_verified = 0, licence_verified_by = NULL, "
                             "licence_verified_at = NULL WHERE source_id = ?", (source["source_id"],))
        conn.execute("COMMIT")
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()
    _log("source_registered", source_id=source["source_id"])


_PLACEHOLDER_NAMES = {"your name", "name", "user", "username", "unknown", "n/a", "na", "none", "-", "?",
                      "todo", "tbd", "xxx", "someone", "me", "admin"}


def check_verifier_name(verified_by: Optional[str]) -> str:
    """The name of the person who verified a licence: refuses blanks and placeholders."""
    name = " ".join((verified_by or "").split())
    if len(name) < 2:
        raise GisImportError("verified_by must be the name of the person who checked the licence")
    if any(c in name for c in "<>{}[]") or name.lower().strip("\"'") in _PLACEHOLDER_NAMES:
        raise GisImportError(f"verified_by looks like a placeholder ({name!r}); give the name of the person "
                             "who checked the licence")
    return name


def verify_source_licence(db_path: str, source_id: str, verified_by: str) -> None:
    """Records that a person has checked the source's licence. Required before activation."""
    verified_by = check_verifier_name(verified_by)
    conn = db.connect(db_path)
    try:
        cur = conn.execute("UPDATE feature_sources SET licence_verified = 1, licence_verified_by = ?, "
                           "licence_verified_at = ? WHERE source_id = ?",
                           (verified_by.strip(), db.utc_now(), source_id))
        if cur.rowcount != 1:
            raise GisImportError(f"Unknown source {source_id}")
    finally:
        conn.close()
    _log("licence_verified", source_id=source_id, verified_by=verified_by.strip())


# ─────────────────────────────────────────────────────────────
#  RUNS AND STAGING
# ─────────────────────────────────────────────────────────────

def _run(conn: sqlite3.Connection, run_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM dataset_import_runs WHERE run_id = ?", (run_id,)).fetchone()
    if not row:
        raise GisImportError(f"Unknown run {run_id}")
    return dict(row)


def staging_path_for(run_id: int) -> str:
    return os.path.join(cfg.subdir("staging"), f"run_{int(run_id)}.db")


def create_run(db_path: str, *, source_id: str, dataset_kind: str, coverage_scope: str,
               source_version: str, source_url: str, original_crs: str,
               file_name: Optional[str] = None, file_sha256: Optional[str] = None,
               file_bytes: Optional[int] = None, raw_path: Optional[str] = None,
               downloaded_at: Optional[str] = None, is_test: bool = False,
               rules: Optional[Dict[str, Any]] = None) -> int:
    """Records a new run (STAGING) and creates its empty staging database. Returns run_id."""
    cfg.ensure_dirs()
    conn = db.connect(db_path)
    try:
        role = db.database_role(conn)
        if role == db.ROLE_STAGING:
            raise GisImportError("Runs are created in the live database, not in a staging database")
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "INSERT INTO dataset_import_runs (source_id, dataset_kind, coverage_scope, source_version, "
            "source_url, file_name, file_sha256, file_bytes, raw_path, original_crs, downloaded_at, "
            "created_at, is_test, status, rules_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'STAGING', ?)",
            (source_id, dataset_kind, coverage_scope, source_version, source_url, file_name, file_sha256,
             file_bytes, raw_path, original_crs, downloaded_at, db.utc_now(), 1 if is_test else 0,
             json.dumps(rules or {}, sort_keys=True)))
        run_id = int(cur.lastrowid)
        spath = staging_path_for(run_id)
        conn.execute("UPDATE dataset_import_runs SET staging_path = ? WHERE run_id = ?", (spath, run_id))
        conn.execute("COMMIT")
        source_row = dict(conn.execute("SELECT * FROM feature_sources WHERE source_id = ?", (source_id,)).fetchone())
        run_row = _run(conn, run_id)
    except sqlite3.IntegrityError as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise GisImportError(f"Cannot create run: {exc}")
    finally:
        conn.close()

    try:
        db.create_database(spath, db.ROLE_STAGING, {"staging_run_id": str(run_id)})
        st = db.connect(spath)
        try:
            st.execute("BEGIN IMMEDIATE")
            st.execute(f"INSERT INTO feature_sources ({', '.join(source_row)}) VALUES ({', '.join('?' for _ in source_row)})",
                       list(source_row.values()))
            st.execute(f"INSERT INTO dataset_import_runs ({', '.join(run_row)}) VALUES ({', '.join('?' for _ in run_row)})",
                       list(run_row.values()))
            st.execute("COMMIT")
        finally:
            st.close()
    except Exception as exc:
        mark_failed(db_path, run_id, f"staging database could not be created: {exc}")
        raise
    _log("run_created", run_id=run_id, source_id=source_id, dataset_kind=dataset_kind,
         coverage_scope=coverage_scope, is_test=bool(is_test), staging=spath)
    return run_id


def open_staging(db_path: str, run_id: int) -> sqlite3.Connection:
    """Read-write connection to a run's staging database (only while the run is STAGING)."""
    conn = db.open_readonly(db_path)
    try:
        run = _run(conn, run_id)
    finally:
        conn.close()
    if run["status"] != "STAGING":
        raise GisImportError(f"Run {run_id} is {run['status']}, not STAGING")
    st = db.connect(run["staging_path"])
    if db.database_role(st) != db.ROLE_STAGING or db.get_meta(st, "staging_run_id") != str(run_id):
        st.close()
        raise GisImportError(f"{run['staging_path']} is not the staging database of run {run_id}")
    return st


def mark_failed(db_path: str, run_id: int, error: str) -> None:
    conn = db.connect(db_path)
    try:
        conn.execute("UPDATE dataset_import_runs SET status = 'FAILED', error = ? "
                     "WHERE run_id = ? AND status IN ('STAGING', 'VALIDATED')", (str(error)[:4000], run_id))
    finally:
        conn.close()
    _log("run_failed", run_id=run_id, error=str(error)[:4000])


def finalize_staging(db_path: str, run_id: int, report: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    """Checks the staging database and marks the run VALIDATED.

    P1 checks: integrity (SQLite, foreign keys, RTree, FTS5), every row belongs to this run,
    at least one row. The P2 validator adds geometry, attribute, hierarchy and duplicate checks.
    """
    conn = db.open_readonly(db_path)
    try:
        run = _run(conn, run_id)
    finally:
        conn.close()
    if run["status"] != "STAGING":
        raise GisImportError(f"Run {run_id} is {run['status']}, not STAGING")
    spath = run["staging_path"]
    st = db.open_readonly(spath)
    try:
        problems: List[str] = []
        integ = db.integrity_report(st)
        if not integ["ok"]:
            problems.append(f"staging integrity: {integ}")
        for t in db.RUN_DATA_TABLES:
            foreign = st.execute(f"SELECT COUNT(*) FROM {t} WHERE run_id <> ?", (run_id,)).fetchone()[0]
            if foreign:
                problems.append(f"{t}: {foreign} rows belong to another run")
        from utils.gis.gis_repository import feature_counts
        counts = feature_counts(st, run_id)
    finally:
        st.close()
    if sum(counts.values()) == 0:
        problems.append("staging database holds no rows")
    if problems:
        mark_failed(db_path, run_id, "; ".join(problems))
        raise GisImportError(f"Run {run_id} failed validation: {problems}")
    sha = db.sha256_file(spath)
    conn = db.connect(db_path)
    try:
        conn.execute("UPDATE dataset_import_runs SET status = 'VALIDATED', validated_at = ?, staging_sha256 = ?, "
                     "feature_counts_json = ?, report_json = ? WHERE run_id = ? AND status = 'STAGING'",
                     (db.utc_now(), sha, json.dumps(counts, sort_keys=True),
                      json.dumps(report or {}, ensure_ascii=False, sort_keys=True), run_id))
    finally:
        conn.close()
    _log("run_validated", run_id=run_id, counts=counts, staging_sha256=sha)
    return counts


# ─────────────────────────────────────────────────────────────
#  ACTIVATION / ROLLBACK / PURGE
# ─────────────────────────────────────────────────────────────

def _copy_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    """Columns copied on activation: all but the integer primary key (renumbered in the live DB)."""
    return [r[1] for r in conn.execute(f"PRAGMA main.table_info({table})") if not r[5]]


def activate_run(db_path: str, run_id: int) -> Dict[str, Any]:
    conn = db.connect(db_path)
    attached = False
    try:
        role = db.database_role(conn)
        if role == db.ROLE_STAGING:
            raise GisImportError("Cannot activate inside a staging database")
        run = _run(conn, run_id)
        source = dict(conn.execute("SELECT * FROM feature_sources WHERE source_id = ?", (run["source_id"],)).fetchone())
        if run["status"] != "VALIDATED":
            raise GisImportError(f"Run {run_id} is {run['status']}; only a VALIDATED run can be activated")
        if run["is_test"] and role == db.ROLE_PRODUCTION:
            raise GisImportError(f"Run {run_id} is test data and can never be activated in the production database")
        if not source["licence_verified"]:
            raise GisImportError(f"The licence of source {source['source_id']} has not been verified")
        spath = run["staging_path"]
        if not spath or not os.path.isfile(spath):
            raise GisImportError(f"Staging database missing: {spath}")
        if db.sha256_file(spath) != run["staging_sha256"]:
            raise GisImportError(f"Staging database of run {run_id} changed after validation")
        st = db.open_readonly(spath)
        try:
            if db.get_meta(st, "staging_run_id") != str(run_id):
                raise GisImportError(f"{spath} is not the staging database of run {run_id}")
        finally:
            st.close()
    except Exception:
        conn.close()
        raise

    backup = db.backup_database(db_path, f"pre_activate_run{run_id}")
    expected = json.loads(run["feature_counts_json"] or "{}")
    copied: Dict[str, int] = {}
    prev_id = None
    try:
        conn.execute("ATTACH DATABASE ? AS stg", (db._uri(spath, "ro"),))
        attached = True
        conn.execute("BEGIN IMMEDIATE")
        if _run(conn, run_id)["status"] != "VALIDATED":
            raise GisImportError(f"Run {run_id} changed status during activation")
        for table in db.RUN_DATA_TABLES:
            cols = ", ".join(_copy_columns(conn, table))
            cur = conn.execute(f"INSERT INTO main.{table} ({cols}) SELECT {cols} FROM stg.{table} WHERE run_id = ?",
                               (run_id,))
            copied[table] = cur.rowcount
            if copied[table] != int(expected.get(table, 0)):
                raise GisImportError(f"{table}: copied {copied[table]} rows, validated {expected.get(table, 0)}")
            if _FAULT_HOOK:
                _FAULT_HOOK(table)
        prev = conn.execute("SELECT run_id FROM dataset_import_runs WHERE status = 'ACTIVE' "
                            "AND dataset_kind = ? AND coverage_scope = ?",
                            (run["dataset_kind"], run["coverage_scope"])).fetchone()
        now = db.utc_now()
        if prev:
            prev_id = int(prev[0])
            conn.execute("UPDATE dataset_import_runs SET status = 'SUPERSEDED', superseded_by = ?, "
                         "deactivated_at = ? WHERE run_id = ?", (run_id, now, prev_id))
        conn.execute("UPDATE dataset_import_runs SET status = 'ACTIVE', activated_at = ?, replaced_run_id = ?, "
                     "backup_path = ?, backup_sha256 = ?, error = NULL WHERE run_id = ?",
                     (now, prev_id, backup["path"], backup["sha256"], run_id))
        conn.execute("COMMIT")
    except Exception as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        if attached:
            conn.execute("DETACH DATABASE stg")
            attached = False
        conn.close()
        mark_failed(db_path, run_id, f"activation failed and was rolled back: {exc}")
        _log("activation_rolled_back", run_id=run_id, error=str(exc), backup=backup["path"])
        raise GisImportError(f"Activation of run {run_id} failed; live data unchanged: {exc}") from exc
    finally:
        if attached:
            conn.execute("DETACH DATABASE stg")

    integ = db.integrity_report(conn, quick=True)
    conn.close()
    if not integ["ok"]:
        restored = db.restore_from_backup(backup["path"], db_path)
        mark_failed(db_path, run_id, f"integrity check failed after activation; restored from backup: {integ}")
        _log("activation_restored_from_backup", run_id=run_id, integrity=integ, restored=restored)
        raise GisImportError(f"Integrity check failed after activating run {run_id}; database restored from backup")
    result = {"run_id": run_id, "replaced_run_id": prev_id, "copied": copied, "backup": backup,
              "integrity": integ}
    _log("run_activated", **result)
    return result


def rollback_run(db_path: str, run_id: int, reason: str) -> Dict[str, Any]:
    """Deactivates an ACTIVE run and re-activates the run it replaced (if that still has its rows)."""
    if not reason or not reason.strip():
        raise GisImportError("A reason is required for a rollback")
    conn = db.connect(db_path)
    try:
        run = _run(conn, run_id)
        if run["status"] != "ACTIVE":
            raise GisImportError(f"Run {run_id} is {run['status']}; only an ACTIVE run can be rolled back")
    except Exception:
        conn.close()
        raise
    backup = db.backup_database(db_path, f"pre_rollback_run{run_id}")
    restored_id = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        now = db.utc_now()
        conn.execute("UPDATE dataset_import_runs SET status = 'ROLLED_BACK', deactivated_at = ?, error = ? "
                     "WHERE run_id = ? AND status = 'ACTIVE'", (now, f"rolled back: {reason.strip()}", run_id))
        prev_id = run["replaced_run_id"]
        if prev_id:
            prev = _run(conn, prev_id)
            purged = "purged_at" in json.loads(prev["report_json"] or "{}")
            if prev["status"] == "SUPERSEDED" and prev["superseded_by"] == run_id and not purged:
                conn.execute("UPDATE dataset_import_runs SET status = 'ACTIVE', superseded_by = NULL, "
                             "deactivated_at = NULL WHERE run_id = ?", (prev_id,))
                restored_id = prev_id
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()
        raise
    integ = db.integrity_report(conn, quick=True)
    conn.close()
    result = {"run_id": run_id, "reactivated_run_id": restored_id, "backup": backup, "integrity": integ}
    _log("run_rolled_back", reason=reason.strip(), **result)
    return result


def withdraw_run(db_path: str, run_id: int, replaced_by: int, reason: str) -> None:
    """Marks a VALIDATED run that was never activated as SUPERSEDED by a newer VALIDATED or ACTIVE
    run of the same dataset kind and scope, so the older run cannot be activated by mistake.
    Its rows stay in its staging database; nothing in the live data changes."""
    if not reason or not reason.strip():
        raise GisImportError("A reason is required")
    conn = db.connect(db_path)
    try:
        old, new = _run(conn, run_id), _run(conn, replaced_by)
        if old["status"] != "VALIDATED":
            raise GisImportError(f"Run {run_id} is {old['status']}; only a VALIDATED run can be withdrawn")
        if new["status"] not in ("VALIDATED", "ACTIVE") or new["run_id"] == run_id or \
                (new["dataset_kind"], new["coverage_scope"]) != (old["dataset_kind"], old["coverage_scope"]):
            raise GisImportError(f"Run {replaced_by} is not a newer run of the same dataset kind and scope")
        conn.execute("UPDATE dataset_import_runs SET status = 'SUPERSEDED', superseded_by = ?, deactivated_at = ?, "
                     "error = ? WHERE run_id = ? AND status = 'VALIDATED'",
                     (replaced_by, db.utc_now(), f"withdrawn before activation: {reason.strip()}", run_id))
    finally:
        conn.close()
    _log("run_withdrawn", run_id=run_id, replaced_by=replaced_by, reason=reason.strip())


def status_report(db_path: str) -> Dict[str, Any]:
    conn = db.open_readonly(db_path)
    try:
        sources = [dict(r) for r in conn.execute(
            "SELECT source_id, name, licence_name, licence_verified, licence_verified_by, licence_verified_at "
            "FROM feature_sources ORDER BY source_id")]
        runs = [dict(r) for r in conn.execute(
            "SELECT run_id, source_id, dataset_kind, coverage_scope, source_version, status, is_test, "
            "validated_at, activated_at, feature_counts_json, error FROM dataset_import_runs ORDER BY run_id")]
        return {"database": db_path, "role": db.database_role(conn), "sources": sources, "runs": runs}
    finally:
        conn.close()


def main(argv: List[str]) -> int:
    """python -m utils.gis.gis_importer status | verify-licence SOURCE --by NAME | activate RUN |
    rollback RUN --reason TEXT   [--db PATH]   (default: the production jarvis_gis.db)"""
    import argparse
    ap = argparse.ArgumentParser(prog="python -m utils.gis.gis_importer")
    ap.add_argument("--db", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    v = sub.add_parser("verify-licence")
    v.add_argument("source_id")
    v.add_argument("--by", required=True)
    a = sub.add_parser("activate")
    a.add_argument("run_id", type=int)
    r = sub.add_parser("rollback")
    r.add_argument("run_id", type=int)
    r.add_argument("--reason", required=True)
    args = ap.parse_args(argv)
    path = args.db or cfg.gis_db_path()
    try:
        if args.cmd == "status":
            out: Any = status_report(path)
        elif args.cmd == "verify-licence":
            verify_source_licence(path, args.source_id, args.by)
            out = status_report(path)["sources"]
        elif args.cmd == "activate":
            out = activate_run(path, args.run_id)
        else:
            out = rollback_run(path, args.run_id, args.reason)
    except (GisImportError, db.GisDatabaseError) as exc:
        print(f"Refused: {exc}")
        return 2
    print(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    return 0


def purge_run(db_path: str, run_id: int) -> Dict[str, int]:
    """Deletes the rows of an inactive run (the run record stays). Refuses the rollback target."""
    conn = db.connect(db_path)
    try:
        run = _run(conn, run_id)
        if run["status"] not in ("SUPERSEDED", "ROLLED_BACK", "FAILED"):
            raise GisImportError(f"Run {run_id} is {run['status']}; only inactive runs can be purged")
        if run["status"] == "SUPERSEDED" and run["superseded_by"]:
            if _run(conn, run["superseded_by"])["status"] == "ACTIVE":
                raise GisImportError(f"Run {run_id} is the rollback target of active run {run['superseded_by']}")
    except Exception:
        conn.close()
        raise
    backup = db.backup_database(db_path, f"pre_purge_run{run_id}")
    deleted: Dict[str, int] = {}
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table in db.RUN_DATA_TABLES:
            deleted[table] = conn.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,)).rowcount
        report = json.loads(run["report_json"] or "{}")
        report["purged_at"] = db.utc_now()
        report["purge_backup"] = backup["path"]
        conn.execute("UPDATE dataset_import_runs SET report_json = ? WHERE run_id = ?",
                     (json.dumps(report, sort_keys=True), run_id))
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()
        raise
    conn.close()
    _log("run_purged", run_id=run_id, deleted=deleted, backup=backup["path"])
    return deleted


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
