"""
test_gis_localities.py
----------------------
GIS P3: locality geometry assembly, types, names, relationships (containment, nearest,
same-as candidates), the locality validator, and the importer end to end - on a synthetic
Overpass response and synthetic districts in a temporary test database (no network, no
real data). Run: python tests/test_gis_localities.py
"""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
TMP = tempfile.mkdtemp(prefix="gis_loc_test_")
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "GIS")

from shapely.geometry import Point, Polygon, box  # noqa: E402

from utils.gis import gis_config as cfg  # noqa: E402
from utils.gis import gis_database as db  # noqa: E402
from utils.gis import gis_importer as imp  # noqa: E402
from utils.gis import gis_repository as repo  # noqa: E402
from utils.gis import gis_search as gs  # noqa: E402
from utils.gis import gis_validator as val  # noqa: E402
from utils.gis import locality_importer as li  # noqa: E402
from utils.gis import locality_resolver as lr  # noqa: E402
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


def ring(minx, miny, maxx, maxy):
    return [{"lon": minx, "lat": miny}, {"lon": maxx, "lat": miny}, {"lon": maxx, "lat": maxy},
            {"lon": minx, "lat": maxy}, {"lon": minx, "lat": miny}]


# ── Geometry assembly ────────────────────────────────────────
g, k, p = lr.assemble_geometry({"type": "node", "id": 1, "lat": 28.6, "lon": 77.2})
check("A1: node -> point", k == "point" and g.equals(Point(77.2, 28.6)))
g, k, p = lr.assemble_geometry({"type": "way", "id": 2, "geometry": ring(77.0, 28.0, 77.1, 28.1)})
check("A2: closed way -> polygon", k == "polygon" and g.geom_type == "Polygon")
g, k, p = lr.assemble_geometry({"type": "way", "id": 3, "geometry": ring(77.0, 28.0, 77.1, 28.1)[:3]})
check("A3: open way -> line", k == "line" and g.geom_type == "LineString")
r = ring(77.0, 28.0, 77.1, 28.1)
rel = {"type": "relation", "id": 4, "members": [
    {"type": "way", "ref": 10, "role": "outer", "geometry": r[:3]},
    {"type": "way", "ref": 11, "role": "outer", "geometry": r[2:]},
    {"type": "way", "ref": 12, "role": "inner", "geometry": ring(77.04, 28.04, 77.06, 28.06)},
    {"type": "node", "ref": 13, "role": "label", "lat": 28.05, "lon": 77.05}]}
g, k, p = lr.assemble_geometry(rel)
check("A4: relation outer ways in pieces are joined; inner way becomes a hole",
      k == "polygon" and abs(g.area - (0.01 - 0.0004)) < 1e-9, (k, p, g.area if g else None))
g, k, p = lr.assemble_geometry({"type": "relation", "id": 5, "members": [
    {"type": "way", "ref": 1, "role": "outer", "geometry": r[:3]}]})
check("A5: relation whose outer ways do not close is not built (reason given)", g is None and "close" in p)
g, k, p = lr.assemble_geometry({"type": "way", "id": 6, "geometry": [None, {"lon": 1, "lat": 1}]})
check("A6: incomplete way geometry is not built", g is None and "incomplete" in p)

# ── Types and names ──────────────────────────────────────────
check("T1: type from place tag", lr.locality_type({"place": "Neighbourhood", "landuse": "residential"}) == "neighbourhood")
check("T2: type from landuse when no place", lr.locality_type({"landuse": "industrial"}) == "industrial_area")
names = lr.names_from_tags({"name": "Lajpat Nagar", "name:en": "Lajpat Nagar", "name:hi": "लाजपत नगर",
                            "alt_name": "LN; Lajpat", "old_name": "Old LN", "short_name": "LJN",
                            "name:hi-Latn": "Lajpat Nagar", "official_name": "Lajpat Nagar I"})
check("N1: names from all name tags, ';' lists split, name:en equal to name skipped",
      ("Lajpat Nagar", "primary", None) in names and ("LN", "alternate", None) in names
      and ("Lajpat", "alternate", None) in names and ("लाजपत नगर", "vernacular", "hi") in names
      and ("Old LN", "old", None) in names and ("LJN", "abbreviation", None) in names
      and ("Lajpat Nagar", "transliteration", "hi-Latn") in names and ("Lajpat Nagar I", "official", None) in names
      and not any(lang == "en" for _, _, lang in names), names)
check("N2: a different name:en is kept as an English alternate",
      ("Lajpat Nagar East", "alternate", "en") in lr.names_from_tags({"name": "LN", "name:en": "Lajpat Nagar East"}))

# ── Relationships (resolver) ─────────────────────────────────
D1, D2 = box(77.0, 28.0, 77.1, 28.1), box(77.1, 28.0, 77.2, 28.1)
districts = [{"feature_id": "adm:D1", "name": "D1", "geom": D1}, {"feature_id": "adm:D2", "name": "D2", "geom": D2}]


def L(fid, name, geom, valid=True):
    return {"feature_id": fid, "name": name, "geom": geom, "valid": valid}


locs = [
    L("A", "Alpha Colony", box(77.01, 28.01, 77.05, 28.05)),
    L("B", "Beta Block", box(77.02, 28.02, 77.03, 28.03)),
    L("C", "Gamma Pocket", Point(77.025, 28.025)),
    L("Dn", "Delta Point", Point(77.055, 28.03)),            # ~490 m east of A's edge
    L("E", "Epsilon", Point(77.09, 28.09)),                  # far from everything
    L("Same", "Alpha Colony", Point(77.04, 28.04)),          # same name inside A
    L("Out", "Outside", Point(76.5, 28.5)),
    L("Str", "Straddle", box(77.08, 28.06, 77.13, 28.07)),  # 40% in D1, 60% in D2
    L("Big", "Huge Area", box(77.11, 28.0, 77.2, 28.1)),     # ~ 87 km²: never a parent
    L("Inside", "In Big", Point(77.15, 28.05)),
    L("Bad", "Bowtie", Polygon([(77.06, 28.06), (77.07, 28.07), (77.07, 28.06), (77.06, 28.07)]), valid=False),
    L("InBad", "In Bowtie", Point(77.0651, 28.0652)),
]
res = lr.resolve(locs, districts)
rels = {(x["child"], x["relation"]): x for x in res["relations"]}
check("R1: every locality inside a district gets it; the outside one is listed",
      res["outside"] == ["Out"] and res["district"]["A"][0] == "adm:D1" and res["district"]["Inside"][0] == "adm:D2")
check("R2: a smaller outline inside a colony -> WITHIN / POLYGON_CONTAINMENT / HIGH",
      rels[("B", "WITHIN")]["parent"] == "A" and rels[("B", "WITHIN")]["confidence"] == "HIGH")
check("R3: a point gets the smallest containing outline", rels[("C", "WITHIN")]["parent"] == "B")
d = rels.get(("Dn", "ADJACENT"))
check("R4: no containing outline -> nearest within 1 km is ADJACENT / NEAREST / LOW with distance",
      d is not None and d["parent"] == "A" and d["confidence"] == "LOW" and 400 < d["distance_m"] < 600, d)
check("R5: nothing within 1 km -> no parent relation (nothing invented)",
      not any(x["child"] == "E" and x["relation"] in ("WITHIN", "ADJACENT") for x in res["relations"]))
same = [x for x in res["relations"] if x["relation"] == "SAME_AS_CANDIDATE"]
check("R6: same name inside the outline -> SAME_AS_CANDIDATE (MEDIUM), never its parent",
      len(same) == 1 and {same[0]["child"], same[0]["parent"]} == {"A", "Same"} and same[0]["confidence"] == "MEDIUM"
      and rels.get(("Same", "WITHIN")) is None)
check("R7: an outline straddling two districts records its share (< 95%)",
      res["district"]["Str"][1] is not None and res["district"]["Str"][1] < 0.95, res["district"]["Str"])
check("R8: an outline over 60 km² is never a parent",
      rels.get(("Inside", "WITHIN")) is None or rels[("Inside", "WITHIN")]["parent"] != "Big")
check("R9: an invalid outline is never used as a container",
      all(x["parent"] != "Bad" for x in res["relations"] if x["relation"] == "WITHIN"))

# ── Importer end to end ──────────────────────────────────────
cfg.ensure_dirs()
DB = os.path.join(cfg.gis_dir(), "loc_test.db")
db.create_database(DB, db.ROLE_TEST)
# Registered from the approved registry, exactly as the importers do (a different licence
# name or URL would count as a licence change and reset the verification).
OSM = next(s for s in imp.load_source_registry()["sources"] if s["source_id"] == "osm")
imp.register_source(DB, OSM)
imp.verify_source_licence(DB, "osm", "unit test")


def write_download(elements, name="localities-DL-2026-01-01T00-00-00Z", tamper=False):
    folder = os.path.join(cfg.subdir("raw"), "osm", name)
    os.makedirs(folder, exist_ok=True)
    body = json.dumps({"osm3s": {"timestamp_osm_base": "2026-01-01T00:00:00Z"}, "elements": elements}).encode()
    open(os.path.join(folder, "response.json"), "wb").write(body + (b" " if tamper else b""))
    json.dump({"state_code": "DL", "endpoint": "https://example.invalid/", "downloaded_at_utc": "2026-01-01T00:00:00Z",
               "osm_base_timestamp": "2026-01-01T00:00:00Z",
               "files": {"response.json": {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}}},
              open(os.path.join(folder, "manifest.json"), "w"))
    return folder


ELEMENTS = [
    {"type": "way", "id": 1, "geometry": ring(77.01, 28.01, 77.05, 28.05),
     "tags": {"name": "Alpha Colony", "landuse": "residential", "name:hi": "अल्फा कॉलोनी", "alt_name": "Alpha Enclave"}},
    {"type": "way", "id": 2, "geometry": ring(77.02, 28.02, 77.03, 28.03), "tags": {"name": "Beta Block", "place": "city_block"}},
    {"type": "node", "id": 3, "lat": 28.025, "lon": 77.025, "tags": {"name": "Gamma Pocket", "place": "neighbourhood"}},
    {"type": "node", "id": 4, "lat": 28.04, "lon": 77.04, "tags": {"name": "Alpha Colony", "place": "suburb"}},
    {"type": "node", "id": 5, "lat": 28.5, "lon": 76.5, "tags": {"name": "Far Away", "place": "village"}},
    {"type": "relation", "id": 6, "members": [{"type": "way", "ref": 1, "role": "outer", "geometry": r[:3]}],
     "tags": {"name": "Broken Relation", "landuse": "residential"}},
    {"type": "node", "id": 3, "lat": 28.025, "lon": 77.025, "tags": {"name": "Gamma Pocket", "place": "neighbourhood"}},
]
folder = write_download(ELEMENTS)
e = raises(lambda: li.import_state_localities("DL", DB, raw_folder=folder, is_test=True), li.LocalityImportError)
check("I1: refused while the state has no ACTIVE administrative boundaries", e is not None and "ACTIVE" in str(e))

# synthetic districts (admin run), activated
rid = imp.create_run(DB, source_id="osm", dataset_kind="admin", coverage_scope="DL", source_version="t",
                     source_url="https://example.invalid/", original_crs="EPSG:4326", is_test=True)
st = imp.open_staging(DB, rid)
repo.insert_feature(st, "admin_units", rid, source_feature_id="relation/0", level="union_territory", name="T", state_code="DL")
for i, dg in enumerate((D1, D2), 1):
    repo.insert_feature(st, "admin_units", rid, source_feature_id=f"relation/{i}", geometry=dg, level="district",
                        name=f"D{i}", parent_feature_id="osm:relation/0", state_code="DL")
st.close()
imp.finalize_staging(DB, rid)
imp.activate_run(DB, rid)

bad = write_download(ELEMENTS, name="localities-DL-2026-01-02T00-00-00Z", tamper=True)
e = raises(lambda: li.import_state_localities("DL", DB, raw_folder=bad, is_test=True), li.LocalityImportError)
check("I2: a response that no longer matches its manifest checksum is refused", e is not None and "SHA-256" in str(e))
outside = os.path.join(TMP, "elsewhere")
os.makedirs(outside)
e = raises(lambda: li.import_state_localities("DL", DB, raw_folder=outside, is_test=True), li.LocalityImportError)
check("I3: downloads outside the GIS raw folder are refused", e is not None and "raw folder" in str(e))

res = li.import_state_localities("DL", DB, raw_folder=folder, is_test=True)
check("I4: import VALIDATED; 4 localities; duplicate element skipped; broken relation and outside point not imported",
      res["status"] == "VALIDATED" and res["rows"]["localities"] == 4
      and res["not_imported"] == {"geometry_not_buildable": 1, "outside_state": 1}, res)
ro = db.open_readonly(DB)
check("I4b: re-registering the source from the registry keeps its licence verification",
      ro.execute("SELECT licence_verified FROM feature_sources WHERE source_id='osm'").fetchone()[0] == 1)
ro.close()
rep = json.load(open(res["report"]["json"], encoding="utf-8"))
check("I5: report lists every not-imported feature with its reason",
      sorted(x["feature_id"] for x in rep["not_imported"]) == ["osm:node/5", "osm:relation/6"])
imp.activate_run(DB, res["run_id"])
ro = db.open_readonly(DB)
active = {r["name"]: dict(r) for r in ro.execute("SELECT * FROM active_localities WHERE geom_kind='polygon'")}
check("I6: active localities carry OSM type, district and the ODbL attribution",
      active["Alpha Colony"]["locality_type"] == "residential_area" and active["Alpha Colony"]["admin_feature_id"] == "osm:relation/1"
      and "OpenStreetMap" in active["Alpha Colony"]["attribution"])
check("I7: FTS search finds Hindi and alternate names",
      [h["entity_feature_id"] for h in gs.search_names(ro, "अल्फा")] == ["osm:way/1"]
      and [h["entity_feature_id"] for h in gs.search_names(ro, "enclave")] == ["osm:way/1"])
hits = sorted(h["name"] for h in se.features_containing_point(ro, "localities", 77.025, 28.025) if h["geom_kind"] == "polygon")
check("I8: point lookup returns the containing outlines", hits == ["Alpha Colony", "Beta Block"], hits)
rows = {(r["child_feature_id"], r["relation"], r["parent_table"]): r["parent_feature_id"] for r in ro.execute(
    "SELECT * FROM locality_relationships WHERE run_id = ?", (res["run_id"],))}
check("I9: relationships stored: districts, nesting and same-as candidate",
      rows[("osm:way/2", "WITHIN", "localities")] == "osm:way/1" and rows[("osm:node/3", "WITHIN", "localities")] == "osm:way/2"
      and rows[("osm:way/1", "WITHIN", "admin_units")] == "osm:relation/1"
      and any(k[1] == "SAME_AS_CANDIDATE" for k in rows), rows)
check("I10: integrity ok after activation (RTree, FTS5, foreign keys)", db.integrity_report(ro)["ok"])
ro.close()

# ── Locality validator errors ────────────────────────────────
rid2 = imp.create_run(DB, source_id="osm", dataset_kind="localities", coverage_scope="DL", source_version="t2",
                      source_url="https://example.invalid/", original_crs="EPSG:4326", is_test=True)
st = imp.open_staging(DB, rid2)
for sfid, geom, adm in (("way/10", box(77.01, 28.01, 77.02, 28.02), "osm:relation/1"),
                        ("way/11", box(77.03, 28.03, 77.04, 28.04), "osm:relation/99"),
                        ("node/12", Point(77.05, 28.05), None)):
    repo.insert_feature(st, "localities", rid2, source_feature_id=sfid, geometry=geom, name=sfid, admin_feature_id=adm,
                        geom_kind="polygon" if geom.geom_type == "Polygon" else "point", locality_type="x")
repo.insert_relationship(st, rid2, "localities", "osm:way/10", "localities", "osm:way/11", "WITHIN", "POLYGON_CONTAINMENT", "HIGH")
repo.insert_relationship(st, rid2, "localities", "osm:way/11", "localities", "osm:way/10", "WITHIN", "POLYGON_CONTAINMENT", "HIGH")
repo.insert_relationship(st, rid2, "localities", "osm:node/12", "localities", "osm:way/404", "ADJACENT", "NEAREST", "LOW", 10.0)
v = val.validate_locality_run(st, rid2, active_admin_ids=["osm:relation/0", "osm:relation/1", "osm:relation/2"])
st.close()
errs = {f["rule"] for f in v["findings"] if f["severity"] == "ERROR"}
check("V1: unknown district, missing district, unknown target and a WITHIN cycle are errors",
      {"district_not_active_admin_unit", "district_missing", "relationship_target_unknown", "within_cycle"} <= errs
      and not v["passed"], errs)
check("V2: the schema still refuses a nearest relation above LOW",
      isinstance(raises(lambda: repo.insert_relationship(imp.open_staging(DB, rid2), rid2, "localities", "osm:way/10",
                                                         "localities", "osm:way/11", "ADJACENT", "NEAREST", "MEDIUM"),
                        sqlite3.IntegrityError), sqlite3.IntegrityError))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
