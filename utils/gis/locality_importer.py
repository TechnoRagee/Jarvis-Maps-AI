"""
locality_importer.py
--------------------
GIS P3: stages a state's OpenStreetMap localities from a preserved Overpass download
(tools/fetch_osm_localities.py -> <GIS>\\raw\\osm\\localities-<STATE>-<osm_base>\\), builds
names and relationships, validates, writes a report and marks the run VALIDATED.
It never downloads and never activates.

Requirements
  - the download's response.json must match the SHA-256 in its manifest;
  - the state's administrative boundaries must be ACTIVE (districts are the containment
    authority for every locality).

Rules
  - a feature is imported only if its geometry can be built exactly from the download and its
    representative point lies inside one of the state's active districts; everything else is
    listed in the report as not imported, with the reason;
  - invalid outlines are stored unchanged (geom_valid = 0) and not used for containment;
  - types come from OSM tags, names from OSM name tags (see utils.gis.locality_resolver).

Run:  python -m utils.gis.locality_importer --state DL [--raw FOLDER] [--db PATH]
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from collections import Counter
from typing import Any, Dict, List, Optional

from utils.gis import gis_config as cfg
from utils.gis import gis_database as db
from utils.gis import gis_importer as imp
from utils.gis import gis_repository as repo
from utils.gis import gis_validator as val
from utils.gis import locality_resolver as lres
from utils.gis.geometry_handler import from_wkb, to_wkb, validate, wkb_sha256

SOURCE_ID = "osm"


class LocalityImportError(Exception):
    pass


def latest_download(state: str) -> str:
    folders = sorted(glob.glob(os.path.join(cfg.subdir("raw"), "osm", f"localities-{state}-*")))
    if not folders:
        raise LocalityImportError(f"No preserved locality download for {state}; run tools/fetch_osm_localities.py")
    return folders[-1]


def _active_districts(live, state: str) -> List[Dict[str, Any]]:
    rows = live.execute("SELECT feature_id, name, geom_wkb FROM active_admin_units "
                        "WHERE level = 'district' AND coverage_scope = ? AND geom_wkb IS NOT NULL", (state,)).fetchall()
    return [{"feature_id": r["feature_id"], "name": r["name"], "geom": from_wkb(r["geom_wkb"])} for r in rows]


def _write_report(run_id: int, report: Dict[str, Any]) -> Dict[str, str]:
    folder = cfg.subdir(os.path.join("imports", "reports"))
    os.makedirs(folder, exist_ok=True)
    jpath = cfg.assert_writable(os.path.join(folder, f"run_{run_id}_report.json"))
    mpath = cfg.assert_writable(os.path.join(folder, f"run_{run_id}_report.md"))
    with open(jpath, "w", encoding="utf-8") as fh:
        fh.write(val.report_json(report))
    v = report["validation"]
    by_rule = Counter((f["severity"], f["rule"]) for f in v["findings"])
    lines = [
        f"# GIS import report - run {run_id} (localities)",
        "",
        f"- Coverage: {report['coverage_scope']}; source: {report['source']['name']} ({report['source']['licence_name']})",
        f"- Attribution: {report['source']['attribution']}",
        f"- Source version: {report['source_version']} (downloaded {report['downloaded_at']})",
        f"- Result: {'PASSED' if v['passed'] else 'FAILED'} - {v['counts']['ERROR']} errors, "
        f"{v['counts']['WARNING']} warnings, {v['counts']['INFO']} notes",
        f"- Elements in download: {report['elements']}; imported: {v['localities']}; "
        f"not imported: {sum(report['not_imported_counts'].values())} {report['not_imported_counts']}",
        f"- Names: {report['names']}",
        "",
        "## Localities by OSM type", "",
    ] + [f"- {k}: {n}" for k, n in v["by_type"].items()] + [
        "", "## Geometry", "", *[f"- {k}: {n}" for k, n in v["by_geometry"].items()],
        "", "## Relationships (relation / method / confidence)", "",
        *[f"- {k}: {n}" for k, n in v["relationships"].items()],
        f"- localities with a parent locality (WITHIN or ADJACENT): {v['parent_locality_found']}; "
        f"without: {v['parent_locality_not_found']}",
        "", "## Findings by rule", "", "| Severity | Rule | Count |", "|---|---|---|",
        *[f"| {s} | {r} | {n} |" for (s, r), n in sorted(by_rule.items())],
        "", "## Not imported (first 40)", "", "| Feature | Name | Reason |", "|---|---|---|",
        *[f"| {x['feature_id']} | {x['name']} | {x['reason']} |" for x in report["not_imported"][:40]],
        "",
    ]
    with open(mpath, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return {"json": jpath, "markdown": mpath}


def import_state_localities(state: str = "DL", db_path: Optional[str] = None, *, raw_folder: Optional[str] = None,
                            is_test: bool = False) -> Dict[str, Any]:
    state = state.upper()
    db_path = db_path or db.init_production_database()
    cfg.ensure_dirs()
    folder = os.path.abspath(raw_folder or latest_download(state))
    raw_root = os.path.abspath(cfg.subdir("raw"))
    if not os.path.normcase(folder).startswith(os.path.normcase(raw_root) + os.sep):
        raise LocalityImportError(f"Downloads are imported only from the GIS raw folder ({raw_root})")
    manifest = json.load(open(os.path.join(folder, "manifest.json"), encoding="utf-8"))
    resp_path = os.path.join(folder, "response.json")
    file_sha = db.sha256_file(resp_path)
    if manifest.get("state_code") != state:
        raise LocalityImportError("Download manifest is for another state")
    if file_sha != manifest["files"]["response.json"]["sha256"]:
        raise LocalityImportError("response.json does not match the SHA-256 in its manifest")

    live = db.open_readonly(db_path)
    try:
        districts = _active_districts(live, state)
        admin_ids = [r[0] for r in live.execute(
            "SELECT feature_id FROM active_admin_units WHERE coverage_scope = ?", (state,))]
    finally:
        live.close()
    if not districts:
        raise LocalityImportError(f"No ACTIVE administrative boundaries for {state}; activate them first")

    reg = {s["source_id"]: s for s in imp.load_source_registry()["sources"]}
    imp.register_source(db_path, reg[SOURCE_ID])

    data = json.load(open(resp_path, encoding="utf-8"))
    elements = data.get("elements", [])
    not_imported: List[Dict[str, Any]] = []
    locs: List[Dict[str, Any]] = []
    seen = set()
    for e in elements:
        tags = e.get("tags", {})
        fid = repo.make_feature_id(SOURCE_ID, f"{e['type']}/{e['id']}")
        if fid in seen:
            continue
        seen.add(fid)
        geom, kind, problem = lres.assemble_geometry(e)
        if geom is None:
            not_imported.append({"feature_id": fid, "name": tags.get("name"), "reason": problem})
            continue
        valid, _ = validate(geom)
        locs.append({"feature_id": fid, "source_feature_id": f"{e['type']}/{e['id']}", "name": tags.get("name"),
                     "geom": geom, "kind": kind, "valid": valid, "tags": tags, "osm_type": e["type"]})
    res = lres.resolve(locs, districts)
    outside = set(res["outside"])
    for x in locs:
        if x["feature_id"] in outside:
            not_imported.append({"feature_id": x["feature_id"], "name": x["name"],
                                 "reason": f"representative point outside {state}'s active districts"})
    inside = [x for x in locs if x["feature_id"] not in outside]

    version = "overpass-" + str(manifest.get("osm_base_timestamp") or manifest["downloaded_at_utc"])
    rules = {"locality": val.DEFAULT_LOCALITY_RULES, "importer": "utils.gis.locality_importer",
             "child_share_min": lres.CHILD_SHARE_MIN, "same_as_point_m": lres.SAME_AS_POINT_M,
             "nearest_locality_max_m": lres.NEAREST_LOCALITY_MAX_M, "max_parent_area_km2": lres.MAX_PARENT_AREA_KM2}
    run_id = imp.create_run(
        db_path, source_id=SOURCE_ID, dataset_kind="localities", coverage_scope=state, source_version=version,
        source_url=manifest["endpoint"], original_crs="EPSG:4326", file_name="response.json", file_sha256=file_sha,
        file_bytes=os.path.getsize(resp_path), raw_path=folder, downloaded_at=manifest["downloaded_at_utc"],
        is_test=is_test, rules=rules)

    names_total = 0
    live = db.open_readonly(db_path)
    try:
        st = imp.open_staging(db_path, run_id)
        try:
            st.execute("BEGIN IMMEDIATE")
            for x in inside:
                dist_fid, _share = res["district"][x["feature_id"]]
                repo.insert_feature(st, "localities", run_id, source_feature_id=x["source_feature_id"],
                                    geometry=x["geom"], name=x["name"], locality_type=lres.locality_type(x["tags"]),
                                    admin_feature_id=dist_fid, geom_kind=x["kind"], state_code=state,
                                    attributes={"osm_type": x["osm_type"], "tags": x["tags"]})
                for name, ntype, lang in lres.names_from_tags(x["tags"]):
                    repo.insert_name(st, run_id, "localities", x["feature_id"], name, ntype, lang)
                    names_total += 1
                repo.insert_relationship(st, run_id, "localities", x["feature_id"], "admin_units", dist_fid,
                                         "WITHIN", "POLYGON_CONTAINMENT", "HIGH")
                wkb = to_wkb(x["geom"])
                prev = live.execute("SELECT MAX(version) FROM geometry_versions WHERE entity_table = 'localities' "
                                    "AND entity_feature_id = ?", (x["feature_id"],)).fetchone()[0]
                st.execute("INSERT INTO geometry_versions (entity_table, entity_feature_id, run_id, version, geom_wkb, "
                           "geom_sha256, valid_from, change_reason) VALUES (?,?,?,?,?,?,?,?)",
                           ("localities", x["feature_id"], run_id, int(prev or 0) + 1, wkb, wkb_sha256(wkb),
                            manifest.get("osm_base_timestamp"), f"OSM locality, {version}"))
            for rel in res["relations"]:
                repo.insert_relationship(st, run_id, "localities", rel["child"], "localities", rel["parent"],
                                         rel["relation"], rel["method"], rel["confidence"], rel["distance_m"])
            shares = {fid: share for fid, (_d, share) in res["district"].items()}
            report_v = val.validate_locality_run(st, run_id, active_admin_ids=admin_ids, district_shares=shares)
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

    src = reg[SOURCE_ID]
    report = {
        "run_id": run_id, "dataset_kind": "localities", "coverage_scope": state, "source_version": version,
        "downloaded_at": manifest["downloaded_at_utc"], "is_test": bool(is_test), "elements": len(elements),
        "raw_folder": folder, "response_sha256": file_sha, "names": names_total,
        "source": {k: src.get(k) for k in ("source_id", "name", "licence_name", "licence_url", "attribution")},
        "not_imported_counts": dict(Counter(
            "outside_state" if "outside" in x["reason"] else "geometry_not_buildable" for x in not_imported)),
        "not_imported": not_imported, "validation": report_v,
    }
    paths = _write_report(run_id, report)
    if not report_v["passed"]:
        imp.mark_failed(db_path, run_id, f"validation failed with {report_v['counts']['ERROR']} errors; see {paths['json']}")
        return {"run_id": run_id, "status": "FAILED", "report": paths, "validation": report_v["counts"]}
    summary = {k: report_v[k] for k in ("passed", "counts", "localities", "by_type", "by_geometry", "relationships",
                                         "parent_locality_found", "parent_locality_not_found")}
    summary.update({"not_imported_counts": report["not_imported_counts"], "report_files": paths})
    counts = imp.finalize_staging(db_path, run_id, summary)
    return {"run_id": run_id, "status": "VALIDATED", "report": paths, "validation": report_v["counts"],
            "rows": counts, "not_imported": report["not_imported_counts"]}


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state", default="DL")
    ap.add_argument("--raw", default=None, help="preserved download folder (default: the latest for the state)")
    ap.add_argument("--db", default=None, help="GIS database (default: the production jarvis_gis.db)")
    args = ap.parse_args(argv)
    try:
        res = import_state_localities(args.state, args.db, raw_folder=args.raw)
    except (LocalityImportError, imp.GisImportError, db.GisDatabaseError) as exc:
        print(f"Refused: {exc}")
        return 2
    print(json.dumps(res, indent=1, ensure_ascii=False, default=str))
    return 0 if res["status"] == "VALIDATED" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
