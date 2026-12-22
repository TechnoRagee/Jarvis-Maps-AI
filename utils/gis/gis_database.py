"""
gis_database.py
---------------
Schema, connections, integrity checks, backup and restore for jarvis_gis.db.

Database roles (gis_metadata.database_role):
  production  the live database (%LOCALAPPDATA%\\JarvisMapsAI\\GIS\\jarvis_gis.db).
              A run marked is_test can never be activated in it.
  test        a database created by the tests in a temporary folder. Test runs may be
              activated here, so activation and rollback are tested on the real code path.
  staging     one per import run (staging\\run_<id>.db). Holds the same schema; only the
              feature tables are copied into the live database on activation.

Provenance: each feature row keeps run_id, source_feature_id, src_crs, imported_at and its
original attributes (attributes_json). Source name, source version, attribution and licence
come from its run and source; the active_<table> views show them on every row.

Run as a script to create the production database (empty, no data):
    python -m utils.gis.gis_database --init
"""

from __future__ import annotations

import datetime as _dt
import glob
import hashlib
import os
import pathlib
import sqlite3
import sys
from typing import Any, Dict, List, Optional

from utils.gis import SCHEMA_VERSION
from utils.gis import gis_config as cfg

ROLE_PRODUCTION, ROLE_TEST, ROLE_STAGING = "production", "test", "staging"
ROLES = (ROLE_PRODUCTION, ROLE_TEST, ROLE_STAGING)

DATASET_KINDS = ("admin", "localities", "roads", "buildings", "water", "poi", "postal")
RUN_STATUSES = ("STAGING", "VALIDATED", "FAILED", "ACTIVE", "SUPERSEDED", "ROLLED_BACK")

# Feature tables: geometry + RTree + active view. Columns after the common ones.
FEATURE_TABLES: Dict[str, str] = {
    "admin_units": """
        level             TEXT NOT NULL CHECK (level IN ('country','state','union_territory',
                              'district','sub_district','block','village','town',
                              'municipality','ward','other')),
        level_label       TEXT,          -- the local term: tehsil, taluk, mandal, block ...
        official_code     TEXT,          -- e.g. LGD or Census code, when the source has one
        code_scheme       TEXT,          -- e.g. 'LGD', 'Census2011'
        parent_feature_id TEXT,          -- NULL when the level above is not known (never forced)
        state_code        TEXT,
        area_km2          REAL""",
    "localities": """
        locality_type     TEXT,          -- colony, sector, society, neighbourhood ...
        admin_feature_id  TEXT,          -- smallest containing admin unit, when known
        geom_kind         TEXT CHECK (geom_kind IN ('polygon','point','line')),
        confidence        TEXT CHECK (confidence IN ('HIGH','MEDIUM','LOW','NOT_FOUND')),
        state_code        TEXT""",
    "roads": """
        road_class        TEXT,
        ref               TEXT,
        length_m          REAL""",
    "buildings": """
        building_type     TEXT,
        height_m          REAL,
        confidence        REAL,
        area_m2           REAL""",
    "water_features": """
        water_type        TEXT,
        area_m2           REAL,
        length_m          REAL""",
    "points_of_interest": """
        category          TEXT,
        subcategory       TEXT""",
    "post_offices": """
        pincode           TEXT NOT NULL CHECK (length(pincode) = 6),
        office_type       TEXT,
        delivery          TEXT,
        circle            TEXT,
        region            TEXT,
        division          TEXT,
        postal_district   TEXT,          -- postal label; NOT an administrative district
        state             TEXT,
        coord_status      TEXT NOT NULL,
        coord_flags       TEXT NOT NULL DEFAULT '[]',
        CHECK (geom_type IS NULL OR geom_type = 'Point')   -- post offices are points only""",
    "postal_codes": """
        pincode           TEXT NOT NULL CHECK (length(pincode) = 6),
        state             TEXT,
        office_count      INTEGER,
        boundary_status   TEXT NOT NULL DEFAULT 'NO_OFFICIAL_BOUNDARY'
                              CHECK (boundary_status IN ('NO_OFFICIAL_BOUNDARY','OFFICIAL_BOUNDARY')),
        -- a PIN code has a geometry only from an official boundary source, never from post offices
        CHECK (geom_wkb IS NULL OR (boundary_status = 'OFFICIAL_BOUNDARY'
                                    AND geom_type IN ('Polygon','MultiPolygon')))""",
}

_COMMON_FEATURE_COLUMNS = """
        fid               INTEGER PRIMARY KEY,           -- row id, also the RTree id
        feature_id        TEXT NOT NULL,                 -- deterministic: <source_id>:<source_feature_id>
        run_id            INTEGER NOT NULL REFERENCES dataset_import_runs(run_id),
        source_feature_id TEXT NOT NULL,
        name              TEXT,
        geom_wkb          BLOB,
        geom_type         TEXT,
        src_crs           TEXT,                          -- CRS of the source before conversion
        minx REAL, miny REAL, maxx REAL, maxy REAL,
        geom_valid        INTEGER CHECK (geom_valid IN (0,1)),
        attributes_json   TEXT NOT NULL DEFAULT '{}',    -- original source attributes, verbatim
        imported_at       TEXT NOT NULL,"""

_COMMON_FEATURE_CHECKS = """,
        UNIQUE (feature_id, run_id),
        CHECK ((geom_wkb IS NULL) = (minx IS NULL)),
        CHECK (minx IS NULL OR (minx <= maxx AND miny <= maxy
               AND minx >= -180 AND maxx <= 180 AND miny >= -90 AND maxy <= 90))"""


def _ddl() -> List[str]:
    kinds = ",".join(f"'{k}'" for k in DATASET_KINDS)
    statuses = ",".join(f"'{s}'" for s in RUN_STATUSES)
    stmts = [
        """CREATE TABLE gis_metadata (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL)""",
        """CREATE TABLE feature_sources (
            source_id           TEXT PRIMARY KEY,
            name                TEXT NOT NULL,
            publisher           TEXT,
            url                 TEXT NOT NULL,
            licence_name        TEXT NOT NULL,
            licence_url         TEXT,
            licence_verified    INTEGER NOT NULL DEFAULT 0 CHECK (licence_verified IN (0,1)),
            licence_verified_by TEXT,
            licence_verified_at TEXT,
            attribution         TEXT NOT NULL,
            terms_checked_at    TEXT,
            notes               TEXT,
            created_at          TEXT NOT NULL,
            CHECK (licence_verified = 0 OR (licence_verified_by IS NOT NULL
                                            AND licence_verified_at IS NOT NULL)))""",
        f"""CREATE TABLE dataset_import_runs (
            run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id       TEXT NOT NULL REFERENCES feature_sources(source_id),
            dataset_kind    TEXT NOT NULL CHECK (dataset_kind IN ({kinds})),
            coverage_scope  TEXT NOT NULL,        -- e.g. 'DL' (state code) or 'IN'
            source_version  TEXT NOT NULL,
            source_url      TEXT NOT NULL,
            file_name       TEXT,
            file_sha256     TEXT,
            file_bytes      INTEGER,
            raw_path        TEXT,
            original_crs    TEXT NOT NULL,
            downloaded_at   TEXT,
            created_at      TEXT NOT NULL,
            validated_at    TEXT,
            activated_at    TEXT,
            deactivated_at  TEXT,
            is_test         INTEGER NOT NULL DEFAULT 0 CHECK (is_test IN (0,1)),
            status          TEXT NOT NULL CHECK (status IN ({statuses})),
            staging_path    TEXT,
            staging_sha256  TEXT,                 -- staging file checksum at validation
            replaced_run_id INTEGER REFERENCES dataset_import_runs(run_id),
            superseded_by   INTEGER REFERENCES dataset_import_runs(run_id),
            backup_path     TEXT,                 -- backup taken just before activation
            backup_sha256   TEXT,
            feature_counts_json TEXT NOT NULL DEFAULT '{{}}',
            rules_json      TEXT NOT NULL DEFAULT '{{}}',
            report_json     TEXT NOT NULL DEFAULT '{{}}',
            error           TEXT)""",
        """CREATE UNIQUE INDEX ux_runs_one_active
            ON dataset_import_runs (dataset_kind, coverage_scope) WHERE status = 'ACTIVE'""",
        "CREATE INDEX idx_runs_status ON dataset_import_runs (status)",
    ]
    for table, extra in FEATURE_TABLES.items():
        stmts.append(f"CREATE TABLE {table} ({_COMMON_FEATURE_COLUMNS}{extra}{_COMMON_FEATURE_CHECKS})")
        stmts.append(f"CREATE INDEX idx_{table}_run ON {table} (run_id)")
        stmts.append(f"CREATE INDEX idx_{table}_feature ON {table} (feature_id)")
        stmts.append(f"CREATE INDEX idx_{table}_name ON {table} (name)")
        stmts.append(f"CREATE VIRTUAL TABLE {table}_rtree USING rtree(id, minx, maxx, miny, maxy)")
        stmts.append(f"""CREATE TRIGGER trg_{table}_rtree_ins AFTER INSERT ON {table}
            WHEN NEW.minx IS NOT NULL BEGIN
              INSERT INTO {table}_rtree VALUES (NEW.fid, NEW.minx, NEW.maxx, NEW.miny, NEW.maxy);
            END""")
        stmts.append(f"""CREATE TRIGGER trg_{table}_rtree_del AFTER DELETE ON {table} BEGIN
              DELETE FROM {table}_rtree WHERE id = OLD.fid;
            END""")
        stmts.append(f"""CREATE TRIGGER trg_{table}_rtree_upd AFTER UPDATE OF minx, miny, maxx, maxy ON {table}
            BEGIN
              DELETE FROM {table}_rtree WHERE id = OLD.fid;
              INSERT INTO {table}_rtree SELECT NEW.fid, NEW.minx, NEW.maxx, NEW.miny, NEW.maxy
                WHERE NEW.minx IS NOT NULL;
            END""")
        stmts.append(f"""CREATE VIEW active_{table} AS
            SELECT t.*, r.source_version, r.coverage_scope, r.dataset_kind,
                   s.source_id, s.name AS source_name, s.attribution,
                   s.licence_name, s.licence_url
            FROM {table} t
            JOIN dataset_import_runs r ON r.run_id = t.run_id
            JOIN feature_sources s     ON s.source_id = r.source_id
            WHERE r.status = 'ACTIVE'""")
    stmts += [
        "CREATE INDEX idx_admin_units_level ON admin_units (level, state_code)",
        "CREATE INDEX idx_admin_units_code ON admin_units (official_code)",
        "CREATE INDEX idx_admin_units_parent ON admin_units (parent_feature_id)",
        "CREATE INDEX idx_localities_admin ON localities (admin_feature_id)",
        "CREATE INDEX idx_post_offices_pin ON post_offices (pincode)",
        "CREATE INDEX idx_postal_codes_pin ON postal_codes (pincode)",
        """CREATE TABLE locality_relationships (
            rel_id            INTEGER PRIMARY KEY,
            run_id            INTEGER NOT NULL REFERENCES dataset_import_runs(run_id),
            child_table       TEXT NOT NULL,
            child_feature_id  TEXT NOT NULL,
            parent_table      TEXT NOT NULL,
            parent_feature_id TEXT NOT NULL,
            relation          TEXT NOT NULL CHECK (relation IN ('WITHIN','PART_OF',
                                  'SAME_AS_CANDIDATE','ADJACENT')),
            method            TEXT NOT NULL CHECK (method IN ('POLYGON_CONTAINMENT','SOURCE_TAG',
                                  'OFFICIAL_CODE','NEAREST')),
            confidence        TEXT NOT NULL CHECK (confidence IN ('HIGH','MEDIUM','LOW')),
            distance_m        REAL,
            created_at        TEXT NOT NULL,
            UNIQUE (run_id, child_table, child_feature_id, parent_table, parent_feature_id, relation),
            CHECK (method <> 'NEAREST' OR confidence = 'LOW'))   -- nearest fallbacks are always LOW""",
        "CREATE INDEX idx_rel_child ON locality_relationships (child_feature_id)",
        "CREATE INDEX idx_rel_parent ON locality_relationships (parent_feature_id)",
        "CREATE INDEX idx_rel_run ON locality_relationships (run_id)",
        """CREATE TABLE alternate_names (
            name_id           INTEGER PRIMARY KEY,
            run_id            INTEGER NOT NULL REFERENCES dataset_import_runs(run_id),
            entity_table      TEXT NOT NULL,
            entity_feature_id TEXT NOT NULL,
            name              TEXT NOT NULL,
            lang              TEXT,
            name_type         TEXT NOT NULL CHECK (name_type IN ('primary','official','alternate',
                                  'old','vernacular','abbreviation','transliteration')),
            created_at        TEXT NOT NULL)""",
        "CREATE INDEX idx_names_entity ON alternate_names (entity_table, entity_feature_id)",
        "CREATE INDEX idx_names_run ON alternate_names (run_id)",
        """CREATE VIRTUAL TABLE names_fts USING fts5(
            name, content='alternate_names', content_rowid='name_id',
            tokenize='unicode61 remove_diacritics 2')""",
        """CREATE TRIGGER trg_names_fts_ins AFTER INSERT ON alternate_names BEGIN
              INSERT INTO names_fts (rowid, name) VALUES (NEW.name_id, NEW.name);
            END""",
        """CREATE TRIGGER trg_names_fts_del AFTER DELETE ON alternate_names BEGIN
              INSERT INTO names_fts (names_fts, rowid, name) VALUES ('delete', OLD.name_id, OLD.name);
            END""",
        """CREATE TRIGGER trg_names_fts_upd AFTER UPDATE OF name ON alternate_names BEGIN
              INSERT INTO names_fts (names_fts, rowid, name) VALUES ('delete', OLD.name_id, OLD.name);
              INSERT INTO names_fts (rowid, name) VALUES (NEW.name_id, NEW.name);
            END""",
        """CREATE TABLE geometry_versions (
            version_id        INTEGER PRIMARY KEY,
            entity_table      TEXT NOT NULL,
            entity_feature_id TEXT NOT NULL,
            run_id            INTEGER NOT NULL REFERENCES dataset_import_runs(run_id),
            version           INTEGER NOT NULL,
            geom_wkb          BLOB NOT NULL,
            geom_sha256       TEXT NOT NULL,
            valid_from        TEXT,
            valid_to          TEXT,
            change_reason     TEXT,
            UNIQUE (entity_table, entity_feature_id, version))""",
        "CREATE INDEX idx_geomver_run ON geometry_versions (run_id)",
        """CREATE TABLE quality_issues (
            issue_id          INTEGER PRIMARY KEY,
            run_id            INTEGER NOT NULL REFERENCES dataset_import_runs(run_id),
            entity_table      TEXT,
            entity_feature_id TEXT,
            severity          TEXT NOT NULL CHECK (severity IN ('INFO','WARNING','ERROR')),
            rule              TEXT NOT NULL,
            detail_json       TEXT NOT NULL DEFAULT '{}',
            status            TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','ACCEPTED','RESOLVED')),
            created_at        TEXT NOT NULL)""",
        "CREATE INDEX idx_issues_run ON quality_issues (run_id)",
    ]
    return stmts


# Tables copied from a staging database into the live database on activation.
RUN_DATA_TABLES = tuple(FEATURE_TABLES) + (
    "locality_relationships", "alternate_names", "geometry_versions", "quality_issues")


class GisDatabaseError(Exception):
    pass


def utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _uri(path: str, mode: str) -> str:
    return pathlib.Path(os.path.abspath(path)).as_uri() + f"?mode={mode}"


def check_sqlite_features() -> None:
    """Raises GisDatabaseError if this SQLite build lacks RTree or FTS5."""
    conn = sqlite3.connect(":memory:")
    try:
        for ddl, name in (("CREATE VIRTUAL TABLE t1 USING rtree(id, a, b)", "RTree"),
                          ("CREATE VIRTUAL TABLE t2 USING fts5(x)", "FTS5")):
            try:
                conn.execute(ddl)
            except sqlite3.OperationalError as exc:
                raise GisDatabaseError(f"SQLite {sqlite3.sqlite_version} has no {name}: {exc}")
    finally:
        conn.close()


def connect(path: str, *, create: bool = False) -> sqlite3.Connection:
    """Read-write connection in autocommit mode (transactions are explicit: BEGIN IMMEDIATE)."""
    path = cfg.assert_writable(path)
    if not create and not os.path.isfile(path):
        raise GisDatabaseError(f"GIS database not found: {path}")
    conn = sqlite3.connect(_uri(path, "rwc" if create else "rw"), uri=True,
                           timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def open_readonly(path: str) -> sqlite3.Connection:
    """Read-only connection. Never creates or changes the file."""
    if not os.path.isfile(path):
        raise GisDatabaseError(f"GIS database not found: {path}")
    conn = sqlite3.connect(_uri(path, "ro"), uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn


def create_database(path: str, role: str, extra_meta: Optional[Dict[str, str]] = None) -> str:
    """Creates a new GIS database with the full schema. Refuses an existing file."""
    if role not in ROLES:
        raise GisDatabaseError(f"Unknown database role: {role}")
    path = cfg.assert_writable(path)
    if os.path.exists(path):
        raise GisDatabaseError(f"Refusing to create over an existing file: {path}")
    check_sqlite_features()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = connect(path, create=True)
    try:
        conn.execute(f"PRAGMA journal_mode = {'WAL' if role != ROLE_STAGING else 'DELETE'}")
        conn.execute("BEGIN IMMEDIATE")
        for stmt in _ddl():
            conn.execute(stmt)
        meta = {"schema_version": str(SCHEMA_VERSION), "database_role": role,
                "created_at": utc_now(), "storage_crs": cfg.STORAGE_CRS,
                "sqlite_version": sqlite3.sqlite_version}
        meta.update(extra_meta or {})
        conn.executemany("INSERT INTO gis_metadata (key, value) VALUES (?, ?)", meta.items())
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        conn.close()
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    conn.close()
    return path


def get_meta(conn: sqlite3.Connection, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM gis_metadata WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def database_role(conn: sqlite3.Connection) -> str:
    role = get_meta(conn, "database_role")
    if role not in ROLES:
        raise GisDatabaseError(f"Not a GIS database (role={role!r})")
    return role


def init_production_database() -> str:
    """Creates the GIS folders and an empty production jarvis_gis.db if it does not exist."""
    cfg.ensure_dirs()
    path = cfg.gis_db_path()
    if not os.path.exists(path):
        create_database(path, ROLE_PRODUCTION)
    conn = open_readonly(path)
    try:
        if database_role(conn) != ROLE_PRODUCTION:
            raise GisDatabaseError(f"{path} is not a production GIS database")
        version = int(get_meta(conn, "schema_version") or 0)
        if version != SCHEMA_VERSION:
            raise GisDatabaseError(f"{path}: schema version {version}, expected {SCHEMA_VERSION}")
    finally:
        conn.close()
    return path


def integrity_report(conn: sqlite3.Connection, quick: bool = False) -> Dict[str, Any]:
    """integrity_check (or quick_check), foreign_key_check and RTree / FTS5 consistency."""
    pragma = "quick_check" if quick else "integrity_check"
    messages = [r[0] for r in conn.execute(f"PRAGMA {pragma}")]
    fk = [tuple(r) for r in conn.execute("PRAGMA foreign_key_check")]
    rtree_mismatch = {}
    for table in FEATURE_TABLES:
        n_geom = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE minx IS NOT NULL").fetchone()[0]
        n_rtree = conn.execute(f"SELECT COUNT(*) FROM {table}_rtree").fetchone()[0]
        if n_geom != n_rtree:
            rtree_mismatch[table] = {"features_with_geometry": n_geom, "rtree_entries": n_rtree}
    # FTS5 keeps one docsize row per indexed name; it must match alternate_names exactly.
    n_names = conn.execute("SELECT COUNT(*) FROM alternate_names").fetchone()[0]
    n_fts = conn.execute("SELECT COUNT(*) FROM names_fts_docsize").fetchone()[0]
    missing = conn.execute("SELECT COUNT(*) FROM alternate_names a "
                           "LEFT JOIN names_fts_docsize d ON d.id = a.name_id "
                           "WHERE d.id IS NULL").fetchone()[0]
    fts_ok = n_names == n_fts and missing == 0
    ok = messages == ["ok"] and not fk and not rtree_mismatch and fts_ok
    return {"ok": ok, pragma: messages, "foreign_key_violations": fk,
            "rtree_mismatch": rtree_mismatch, "fts_ok": fts_ok,
            "fts": {"names": n_names, "indexed": n_fts, "missing": missing}}


def backup_database(src_path: str, label: str) -> Dict[str, Any]:
    """Online backup (SQLite backup API) into backups\\, checked and checksummed."""
    cfg.ensure_dirs()
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:60]
    dest = cfg.assert_writable(os.path.join(cfg.subdir("backups"), f"jarvis_gis_{stamp}_{safe}.db"))
    src = open_readonly(src_path)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode = DELETE")
    finally:
        dst.close()
        src.close()
    chk = open_readonly(dest)
    try:
        report = integrity_report(chk)
    finally:
        chk.close()
    if not report["ok"]:
        raise GisDatabaseError(f"Backup failed its integrity check: {report}")
    info = {"path": dest, "sha256": sha256_file(dest), "bytes": os.path.getsize(dest),
            "created_at": utc_now(), "integrity": "ok"}
    prune_backups()
    return info


def prune_backups(keep: int = cfg.BACKUP_KEEP, db_path: Optional[str] = None) -> List[str]:
    """Deletes older jarvis_gis_*.db backups beyond `keep`, never one an active run refers to."""
    folder = cfg.subdir("backups")
    files = sorted(glob.glob(os.path.join(folder, "jarvis_gis_*.db")), key=os.path.getmtime, reverse=True)
    referenced = set()
    path = db_path or cfg.gis_db_path()
    if os.path.isfile(path):
        conn = open_readonly(path)
        try:
            referenced = {os.path.normcase(r[0]) for r in conn.execute(
                "SELECT backup_path FROM dataset_import_runs WHERE status = 'ACTIVE' AND backup_path IS NOT NULL")}
        except sqlite3.DatabaseError:
            pass
        finally:
            conn.close()
    removed = []
    for f in files[keep:]:
        if os.path.normcase(f) in referenced:
            continue
        os.remove(cfg.assert_writable(f))
        removed.append(f)
    return removed


def restore_from_backup(backup_path: str, dest_path: str) -> Dict[str, Any]:
    """Copies a verified backup over the GIS database (SQLite backup API)."""
    cfg.assert_writable(dest_path)
    chk = open_readonly(backup_path)
    try:
        report = integrity_report(chk)
        if not report["ok"]:
            raise GisDatabaseError(f"Backup is not sound, not restoring: {report}")
    finally:
        chk.close()
    src = open_readonly(backup_path)
    dst = connect(dest_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    conn = open_readonly(dest_path)
    try:
        return integrity_report(conn)
    finally:
        conn.close()


def schema_summary(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT type, name, tbl_name FROM sqlite_master "
                        "WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()
    return [dict(r) for r in rows]


def main(argv: List[str]) -> int:
    if "--init" in argv:
        path = init_production_database()
        conn = open_readonly(path)
        try:
            print(path)
            print(integrity_report(conn))
        finally:
            conn.close()
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
