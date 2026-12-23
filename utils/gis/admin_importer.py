"""
admin_importer.py
-----------------
GIS P2: imports a state's verified OpenStreetMap administrative boundaries into a staging
run, validates them and writes an import report. It does NOT activate the run: activation
needs a person to verify the source licence first (gis_importer.verify_source_licence).

Source (already downloaded and verified in Phase 2; nothing is downloaded here):
  boundaries/admin/<STATE>/districts.geojson + manifest.json   (tools/fetch_admin_boundaries.py)
  boundaries/states/<STATE>.json + manifest.json                (reference outline, checks only)
The project files are only read. Copies go to <GIS>\\raw\\osm\\<version>\\, are checked
against the manifests' SHA-256 values and marked read-only.

What is imported
  - the state / UT as an admin unit WITHOUT geometry (name and OSM relation only): the
    approved registry assigns India and state outlines to Survey of India data;
  - each district with its OSM geometry, parent = the state / UT unit, geodesic area,
    all OSM properties kept verbatim, its name in alternate_names, and a geometry version.
No unit, name or level is invented; sub-districts are not imported because OSM has none
for Delhi (recorded in the manifest).

Run:  python -m utils.gis.admin_importer --state DL            (production database)
      python -m utils.gis.admin_importer --state DL --db PATH  (another GIS database)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import stat
import sys
from typing import Any, Dict, List, Optional

from shapely.geometry import shape

from utils.gis import gis_config as cfg
from utils.gis import gis_database as db
from utils.gis import gis_importer as imp
from utils.gis import gis_repository as repo
from utils.gis import gis_validator as val
from utils.gis.coordinate_transformer import geodesic_area_m2
from utils.gis.geometry_handler import to_wkb, wkb_sha256

SOURCE_ID = "osm"
STATE_LEVEL = {"DL": "union_territory"}           # Delhi is the National Capital Territory (a UT)
REFERENCE_SOURCE = {"DL": "delhi_revenue_dept"}   # registry entry with the official district names


class AdminImportError(Exception):
    pass


def _paths(state: str, root: Optional[str] = None) -> Dict[str, str]:
    root = root or cfg.project_root()
    return {
        "districts": os.path.join(root, "boundaries", "admin", state, "districts.geojson"),
        "admin_manifest": os.path.join(root, "boundaries", "admin", state, "manifest.json"),
        "outline": os.path.join(root, "boundaries", "states", f"{state}.json"),
        "states_manifest": os.path.join(root, "boundaries", "states", "manifest.json"),
    }


def _read_json(path: str) -> Any:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def preserve_raw_files(source_id: str, version: str, files: Dict[str, str],
                       expected_sha: Dict[str, str]) -> Dict[str, Dict[str, Any]]:
    """Copies source files into <GIS>\\raw\\<source>\\<version>\\, verifies checksums, marks read-only.

    An existing copy is reused only if it is byte-identical; a different file is refused.
    """
    safe_version = "".join(c if c.isalnum() or c in "-_." else "-" for c in version)
    folder = cfg.assert_writable(os.path.join(cfg.subdir("raw"), source_id, safe_version))
    os.makedirs(folder, exist_ok=True)
    out: Dict[str, Dict[str, Any]] = {}
    for key, src in files.items():
        src_sha = db.sha256_file(src)
        if key in expected_sha and src_sha != expected_sha[key]:
            raise AdminImportError(f"{src}: SHA-256 {src_sha} does not match its manifest ({expected_sha[key]})")
        dest = cfg.assert_writable(os.path.join(folder, os.path.basename(src) if key != "states_manifest"
                                                else "states_manifest.json"))
        if os.path.exists(dest):
            if db.sha256_file(dest) != src_sha:
                raise AdminImportError(f"A different file is already preserved at {dest}")
        else:
            shutil.copyfile(src, dest)
            if db.sha256_file(dest) != src_sha:
                raise AdminImportError(f"Copy of {src} does not match the original")
            os.chmod(dest, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        out[key] = {"source": src, "preserved": dest, "sha256": src_sha, "bytes": os.path.getsize(dest)}
    sums = os.path.join(folder, "SHA256SUMS.txt")
    if not os.path.exists(sums):
        with open(cfg.assert_writable(sums), "w", encoding="utf-8") as fh:
            for v in out.values():
                fh.write(f"{v['sha256']}  {os.path.basename(v['preserved'])}\n")
    return out


def _reference_names(state: str) -> Dict[str, List[str]]:
    src_id = REFERENCE_SOURCE.get(state)
    if not src_id:
        return {}
    for s in imp.load_source_registry()["sources"]:
        if s["source_id"] == src_id and s.get("reference_district_names"):
            return {"district": [n if "delhi" in n.lower() else f"{n} Delhi" for n in s["reference_district_names"]]}
    return {}


def _registry_source(source_id: str) -> Dict[str, Any]:
    reg = imp.load_source_registry()
    if reg.get("approval_status") != "APPROVED":
        raise AdminImportError("The source registry is not approved")
    for s in reg["sources"]:
        if s["source_id"] == source_id:
            if s["status"] != "RECOMMENDED":
                raise AdminImportError(f"Source {source_id} is {s['status']} in the registry")
            return s
    raise AdminImportError(f"Source {source_id} is not in the registry")


def _write_report(run_id: int, report: Dict[str, Any]) -> Dict[str, str]:
    folder = cfg.subdir(os.path.join("imports", "reports"))
    os.makedirs(folder, exist_ok=True)
    jpath = cfg.assert_writable(os.path.join(folder, f"run_{run_id}_report.json"))
    mpath = cfg.assert_writable(os.path.join(folder, f"run_{run_id}_report.md"))
    with open(jpath, "w", encoding="utf-8") as fh:
        fh.write(val.report_json(report))
    v = report["validation"]
    lines = [
        f"# GIS import report - run {run_id}",
        "",
        f"- Dataset: {report['dataset_kind']} / {report['coverage_scope']}",
        f"- Source: {report['source']['name']} ({report['source']['licence_name']})",
        f"- Attribution: {report['source']['attribution']}",
        f"- Source version: {report['source_version']} (downloaded {report['downloaded_at']})",
        f"- Result: {'PASSED' if v['passed'] else 'FAILED'} - "
        f"{v['counts']['ERROR']} errors, {v['counts']['WARNING']} warnings, {v['counts']['INFO']} notes",
        f"- Units: {v['units']} {v['units_by_level']}",
        "",
        "## Preserved source files",
        "",
        "| File | SHA-256 | Bytes |",
        "|---|---|---|",
    ]
    lines += [f"| {os.path.basename(f['preserved'])} | `{f['sha256']}` | {f['bytes']} |"
              for f in report["raw_files"].values()]
    lines += ["", "## Checks", ""] + [f"- {k}: {json.dumps(x, ensure_ascii=False)}" for k, x in v["checks"].items()]
    lines += ["", "## Findings", "", "| Severity | Rule | Feature | Detail |", "|---|---|---|---|"]
    lines += [f"| {f['severity']} | {f['rule']} | {f['feature_id'] or ''} | {json.dumps(f['detail'], ensure_ascii=False)} |"
              for f in v["findings"]] or ["| - | none | | |"]
    lines += ["", "## Units", "", "| Feature ID | Name | Level | Parent | Area km² | Inside reference |",
              "|---|---|---|---|---|---|"]
    lines += [f"| {u['feature_id']} | {u['name']} | {u['level']} | {u['parent_feature_id'] or ''} | "
              f"{'' if u['area_km2'] is None else u['area_km2']} | "
              f"{'' if u['share_inside_reference'] is None else u['share_inside_reference']} |"
              for u in v["unit_summary"]]
    lines += ["", f"Not imported: {json.dumps(report.get('not_imported', {}), ensure_ascii=False)}", ""]
    with open(mpath, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return {"json": jpath, "markdown": mpath}


def import_state_admin(state: str = "DL", db_path: Optional[str] = None, *, is_test: bool = False,
                       root: Optional[str] = None) -> Dict[str, Any]:
    """Stages and validates one state's OSM admin boundaries. Returns a summary (run is not activated)."""
    state = state.upper()
    if state not in STATE_LEVEL:
        raise AdminImportError(f"No P2 import defined for {state}")
    db_path = db_path or db.init_production_database()
    cfg.ensure_dirs()
    p = _paths(state, root)
    for k, path in p.items():
        if not os.path.isfile(path):
            raise AdminImportError(f"Missing source file ({k}): {path}")

    admin_manifest = _read_json(p["admin_manifest"])
    states_manifest = _read_json(p["states_manifest"])
    if admin_manifest.get("state_code") != state:
        raise AdminImportError("Manifest state code mismatch")
    if "ODbL" not in admin_manifest.get("licence", {}).get("name", ""):
        raise AdminImportError("Manifest licence is not ODbL")
    outline_meta = states_manifest["files"].get(f"{state}.json", {})
    if not outline_meta.get("verified") or outline_meta.get("osm_relation") != admin_manifest.get("state_osm_relation"):
        raise AdminImportError("Reference outline is not the verified outline of the same OSM relation")

    source = _registry_source(SOURCE_ID)
    imp.register_source(db_path, source)

    downloaded_at = admin_manifest["downloaded_at_utc"]
    version = "overpass-" + downloaded_at.replace("+00:00", "Z")
    raw = preserve_raw_files(SOURCE_ID, version, p, {
        "districts": admin_manifest["files"]["districts.geojson"]["sha256"],
        "outline": outline_meta["sha256"],
    })

    rules = {"admin": val.DEFAULT_ADMIN_RULES, "importer": "utils.gis.admin_importer",
             "state_geometry_imported": False,
             "state_geometry_note": "India and state outlines are assigned to Survey of India data in the approved registry"}
    run_id = imp.create_run(
        db_path, source_id=SOURCE_ID, dataset_kind="admin", coverage_scope=state, source_version=version,
        source_url="https://overpass-api.de/api/interpreter", original_crs="EPSG:4326",
        file_name="districts.geojson", file_sha256=raw["districts"]["sha256"], file_bytes=raw["districts"]["bytes"],
        raw_path=os.path.dirname(raw["districts"]["preserved"]), downloaded_at=downloaded_at,
        is_test=is_test, rules=rules)

    live = db.open_readonly(db_path)
    try:
        def next_version(feature_id: str) -> int:
            row = live.execute("SELECT MAX(version) FROM geometry_versions WHERE entity_table = 'admin_units' "
                               "AND entity_feature_id = ?", (feature_id,)).fetchone()
            return int(row[0] or 0) + 1

        features = _read_json(p["districts"])["features"]
        outline = shape(_read_json(p["outline"])["polygon_geom"])
        state_rel = admin_manifest["state_osm_relation"]
        st = imp.open_staging(db_path, run_id)
        try:
            st.execute("BEGIN IMMEDIATE")
            state_fid = repo.make_feature_id(SOURCE_ID, f"relation/{state_rel}")
            repo.insert_feature(st, "admin_units", run_id, source_feature_id=f"relation/{state_rel}",
                                geometry=None, name=admin_manifest["state_name"], level=STATE_LEVEL[state],
                                level_label="National Capital Territory" if state == "DL" else None,
                                state_code=state,
                                attributes={"osm_type": "relation", "osm_id": state_rel,
                                            "geometry_not_imported": rules["state_geometry_note"]})
            repo.insert_name(st, run_id, "admin_units", state_fid, admin_manifest["state_name"], "primary")
            for f in features:
                props = f["properties"]
                if props.get("osm_type") != "relation" or not props.get("osm_id"):
                    raise AdminImportError(f"Feature without an OSM relation ID: {props}")
                sfid = f"relation/{props['osm_id']}"
                geom = shape(f["geometry"])
                fid_text = repo.make_feature_id(SOURCE_ID, sfid)
                repo.insert_feature(st, "admin_units", run_id, source_feature_id=sfid, geometry=geom,
                                    name=props.get("name"), level="district", level_label="district",
                                    parent_feature_id=state_fid, state_code=state,
                                    area_km2=round(geodesic_area_m2(geom) / 1e6, 4), attributes=props)
                repo.insert_name(st, run_id, "admin_units", fid_text, props["name"], "primary")
                local = (props.get("name_local") or "").strip()
                if local and local != props["name"]:
                    repo.insert_name(st, run_id, "admin_units", fid_text, local, "vernacular")
                wkb = to_wkb(geom)
                st.execute("INSERT INTO geometry_versions (entity_table, entity_feature_id, run_id, version, "
                           "geom_wkb, geom_sha256, valid_from, change_reason) VALUES (?,?,?,?,?,?,?,?)",
                           ("admin_units", fid_text, run_id, next_version(fid_text), wkb, wkb_sha256(wkb),
                            downloaded_at, f"OSM admin boundary, {version}"))
            report_v = val.validate_admin_run(st, run_id, expected_state_code=state, reference_outline=outline,
                                              reference_names=_reference_names(state))
            st.execute("COMMIT")
        except Exception:
            if st.in_transaction:
                st.execute("ROLLBACK")
            raise
        finally:
            st.close()
    except Exception as exc:
        imp.mark_failed(db_path, run_id, f"import failed: {exc}")
        raise
    finally:
        live.close()

    report = {
        "run_id": run_id, "dataset_kind": "admin", "coverage_scope": state, "source_version": version,
        "downloaded_at": downloaded_at, "is_test": bool(is_test),
        "source": {k: source.get(k) for k in ("source_id", "name", "licence_name", "licence_url", "attribution")},
        "raw_files": raw, "validation": report_v,
        "not_imported": admin_manifest.get("not_available", {}) | {"state_geometry": rules["state_geometry_note"]},
    }
    paths = _write_report(run_id, report)
    if not report_v["passed"]:
        imp.mark_failed(db_path, run_id, f"validation failed with {report_v['counts']['ERROR']} errors; see {paths['json']}")
        return {"run_id": run_id, "status": "FAILED", "report": paths, "validation": report_v["counts"]}
    summary = {k: report_v[k] for k in ("passed", "counts", "units", "units_by_level", "checks")}
    summary["report_files"] = paths
    counts = imp.finalize_staging(db_path, run_id, summary)
    return {"run_id": run_id, "status": "VALIDATED", "report": paths, "validation": report_v["counts"],
            "rows": counts}


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", default="DL")
    ap.add_argument("--db", default=None, help="GIS database (default: the production jarvis_gis.db)")
    args = ap.parse_args(argv)
    res = import_state_admin(args.state, args.db)
    print(json.dumps(res, indent=1, ensure_ascii=False, default=str))
    return 0 if res["status"] == "VALIDATED" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
