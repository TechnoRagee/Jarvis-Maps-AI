"""
test_locality_resolver.py
-------------------------
Phase 2 (B1, B2, D1-D4, D6) tests: Parent Area by OSM polygon containment, source and
nearest-locality fallbacks, NOT_FOUND blanks, district authority from the verified
boundaries, the jarvis_maps.db schema guard, and Excel export / importer compatibility.
Run: python tests/test_locality_resolver.py
"""
import copy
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
os.environ.setdefault("JARVIS_GEO_CACHE_FILE", os.path.join(tempfile.mkdtemp(), "geo_cache_test.db"))


def _md5(path):
    if not os.path.exists(path):
        return None
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


PROTECTED = [os.path.join(ROOT, p) for p in ("jarvis_maps.db", "delhi data.xlsx",
                                              "boundaries/districts/DL.json", "boundaries/states/DL.json")]
BEFORE = {p: _md5(p) for p in PROTECTED}

import utils.area_explorer as ae  # noqa: E402
from utils.locality_resolver import resolve_parent_areas, apply_district_authority, resolve_localities  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


def box(w, s, e, n):
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


def osm(name, lat, lon, geom=None, st="suburb", osm_id=None, **kw):
    r = {"name": name, "latitude": lat, "longitude": lon, "source": "OpenStreetMap",
         "osm_id": osm_id or f"relation/{abs(hash(name)) % 10**6}", "settlement_type": st,
         "display_type": st.title(), "geometry": geom, "parent_area": "", "parent_source": ""}
    r.update(kw)
    return r


def gm(name, lat, lon, parent="", **kw):
    r = {"name": name, "latitude": lat, "longitude": lon, "source": "Google Maps",
         "settlement_type": "society", "display_type": "Society", "parent_area": parent,
         "parent_source": "Google Maps card address" if parent else ""}
    r.update(kw)
    return r


SAKET = box(77.20, 28.515, 77.225, 28.535)          # ~ 6 km²
SOUTH_ZONE = box(77.15, 28.48, 77.28, 28.56)         # ~ 115 km² (too big to be a parent)
WARD = box(77.19, 28.505, 77.235, 28.545)            # ~ 22 km², contains Saket

# ── B1: containment ──────────────────────────────────────────────────────────
recs = [osm("Saket", 28.525, 77.212, SAKET, osm_id="relation/1"),
        osm("Ward 165", 28.525, 77.212, WARD, st="ward", osm_id="relation/2"),
        osm("South Zone", 28.52, 77.21, SOUTH_ZONE, st="ward", osm_id="relation/3"),
        gm("Press Enclave Apartments", 28.5300, 77.2150, parent="Malviya Nagar")]
resolve_parent_areas(recs, "Delhi")
g = recs[3]
check("B1a: point inside OSM polygons gets the smallest containing locality (HIGH)",
      g["parent_area"] == "Saket" and g["parent_confidence"] == "HIGH", f"{g['parent_area']} / {g['parent_confidence']}")
check("B1b: containment overrides the Google card address, and the source names the OSM ID",
      "OSM polygon containment" in g["parent_source"] and "osm:relation/1" in g["parent_source"], g["parent_source"])
check("B1c: a locality polygon's parent is a larger containing locality, never itself",
      recs[0]["parent_area"] == "Ward 165" and recs[0]["parent_confidence"] == "HIGH", recs[0]["parent_area"])
check("B1d: outlines larger than 60 km² (whole zones) are not used as parents",
      recs[1]["parent_area"] != "South Zone", f"Ward 165 parent={recs[1]['parent_area']!r}")

soc = [osm("Kalkaji DDA Flats", 28.5390, 77.2590, box(77.25, 28.53, 77.27, 28.55), st="society", osm_id="way/9"),
       gm("Some Apartments", 28.5400, 77.2600)]
resolve_parent_areas(soc, "Delhi")
check("B1e: a society outline is never used as a parent", soc[1]["parent_area"] != "Kalkaji DDA Flats",
      repr(soc[1]["parent_area"]))

# ── B1: fallbacks ────────────────────────────────────────────────────────────
src = [osm("Saket", 28.525, 77.212, SAKET, osm_id="relation/1"),
       gm("Pocket L, Sarita Vihar", 28.5300, 77.2900, parent="Sarita Vihar")]
resolve_parent_areas(src, "Delhi")
check("B1f: no containment -> keep the source's own parent as LOW, with its source",
      src[1]["parent_area"] == "Sarita Vihar" and src[1]["parent_confidence"] == "LOW"
      and src[1]["parent_source"] == "Google Maps card address", f"{src[1]['parent_source']}")

near = [osm("Saket", 28.525, 77.212, SAKET, osm_id="relation/1"),
        gm("Lonely Apartments", 28.5386, 77.2120)]       # ~400 m north of the Saket outline
resolve_parent_areas(near, "Delhi")
check("B1g: nearest OSM locality within 1 km -> LOW, distance recorded",
      near[1]["parent_area"] == "Saket" and near[1]["parent_confidence"] == "LOW"
      and near[1]["parent_source"].startswith("Nearest OSM locality (") and "osm:relation/1" in near[1]["parent_source"],
      near[1]["parent_source"])

nodes = [osm("Hauz Khas", 28.5494, 77.2001, None, osm_id="node/77"), gm("Village Apartments", 28.5520, 77.2010)]
resolve_parent_areas(nodes, "Delhi")
check("B1h: an OSM locality point can be the nearest fallback", nodes[1]["parent_area"] == "Hauz Khas"
      and "node/77" in nodes[1]["parent_source"], nodes[1]["parent_source"])

none = [osm("Saket", 28.525, 77.212, SAKET, osm_id="relation/1"), gm("Far Away Apartments", 28.60, 77.30)]
resolve_parent_areas(none, "Delhi")
check("B1i: nothing within 1 km and no source parent -> blank, NOT_FOUND, no source",
      none[1]["parent_area"] == "" and none[1]["parent_confidence"] == "NOT_FOUND" and none[1]["parent_source"] == "")

again = copy.deepcopy(recs)
resolve_parent_areas(again, "Delhi")
check("B1j: running the resolver again gives the same result (idempotent)",
      [(r["parent_area"], r["parent_confidence"]) for r in again] == [(r["parent_area"], r["parent_confidence"]) for r in recs])

# ── D1: no city placeholder ──────────────────────────────────────────────────
n1 = ae._normalize_gmaps_result({"name": "X Apartments", "parent_area": "Delhi", "latitude": 28.6, "longitude": 77.2},
                                fallback_city="delhi, DL", state_code="DL")
n2 = ae._normalize_gmaps_result({"name": "Y Apartments", "parent_area": "Sarita Vihar", "latitude": 28.6, "longitude": 77.2},
                                fallback_city="delhi, DL", state_code="DL")
check("D1a: Google row with only the city as parent gets a blank Parent Area", n1["parent_area"] == "" and n1["parent_source"] == "")
check("D1b: Google row keeps a real card-address parent with its source",
      n2["parent_area"] == "Sarita Vihar" and n2["parent_source"] == "Google Maps card address")

# ── B2 / D4: district authority ──────────────────────────────────────────────
ae._STATE_DISTRICTS_CACHE.clear()
dmap = ae.load_state_districts("DL")
check("D4a: districts load from the new verified OSM file (13 districts)",
      len(dmap) == 13 and "Central North Delhi" in dmap, f"{len(dmap)} districts")
check("D4b: district source label carries the download date",
      all("downloaded" in v.get("source_label", "") for v in dmap.values()), next(iter(dmap.values()))["source_label"])
cp = [{"name": "Connaught Place", "latitude": 28.6315, "longitude": 77.2167, "state_code": "DL", "district": "Wrong"},
      {"name": "Cyber City", "latitude": 28.4950, "longitude": 77.0890, "state_code": "DL", "district": "Gurugram"}]
apply_district_authority(cp)
check("D4c: boundary district overrides a conflicting source value, with its source",
      cp[0]["district"] == "New Delhi" and "OSM district boundary" in cp[0]["district_source"], f"{cp[0]['district']}")
check("D4d: a point outside every Delhi district keeps its source value", cp[1]["district"] == "Gurugram")

ae._STATE_DISTRICTS_CACHE.clear()
_real_exists = ae.os.path.exists
ae.os.path.exists = lambda p: False if p.replace("\\", "/").endswith("admin/DL/districts.geojson") else _real_exists(p)
try:
    old = ae.load_state_districts("DL")
finally:
    ae.os.path.exists = _real_exists
    ae._STATE_DISTRICTS_CACHE.clear()
check("D4e: without the new file, the older district file is used as fallback",
      len(old) == 11 and all("older cached file" in v.get("source_label", "") for v in old.values()), f"{len(old)} districts")

manifest = json.load(open(os.path.join(ROOT, "boundaries", "admin", "DL", "manifest.json"), encoding="utf-8"))
check("D3a: manifest records source, download date and ODbL licence",
      manifest["licence"]["name"].startswith("Open Database License") and manifest.get("downloaded_at_utc")
      and "OpenStreetMap" in manifest["source"])
check("D3b: manifest checksum matches the bundled districts file",
      manifest["files"]["districts.geojson"]["sha256"] ==
      hashlib.sha256(open(os.path.join(ROOT, "boundaries", "admin", "DL", "districts.geojson"), "rb").read()).hexdigest())
check("D3c: manifest states that sub-district boundaries are not available in OSM",
      "subdistricts.geojson" in manifest.get("not_available", {}))

# ── D2: no schema change to the harvest database ─────────────────────────────
tmpdb = os.path.join(tempfile.mkdtemp(), "harvest_test.db")
conn = ae.init_area_harvest_db(tmpdb)
tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
check("D2a: area_tile_records is not created while disabled", "area_tile_records" not in tables
      and ae.AREA_TILE_LINKS_ENABLED is False, str(sorted(tables)))
ae.save_area_records_batch(conn, [ae.AreaRecord(osm_id="node/1", name="Saket", settlement_type="suburb",
                                                latitude=28.52, longitude=77.21, tile_id="RX_T0")])
back = ae.load_saved_area_records_for_tiles(conn, {"RX_T0"}, None)
check("D2b: resume still reloads saved records by tile_id", len(back) == 1 and back[0].name == "Saket")
cols = [r[1] for r in conn.execute("PRAGMA table_info(area_explorer_results)")]
check("D2c: provenance fields are not added to the harvest results table",
      not any(c in cols for c in ("parent_source", "parent_confidence", "district_source")))
conn.close()

# ── Excel export, attribution and importer compatibility ─────────────────────
import pandas as pd  # noqa: E402
from utils.area_boundary_validator import load_area_records  # noqa: E402

rows = [dict(r, state_code="DL", district="South Delhi") for r in copy.deepcopy(near)] + \
       [dict(gm("Far Away Apartments", 28.60, 77.30), state_code="DL", district="East Delhi")]
resolve_localities(rows, "Delhi", "DL")
xlsx = os.path.join(tempfile.mkdtemp(), "areas.xlsx")
ae.save_area_to_excel(rows, xlsx)
xl = pd.ExcelFile(xlsx)
check("X1: sheets are data, Merge Audit, Sources & Licence (data first)",
      xl.sheet_names == ["Sheet1", "Merge Audit", "Sources & Licence"], str(xl.sheet_names))
df = xl.parse(0)
_cols = list(df.columns)
check("X2: Parent Source and Parent Confidence appended after the earlier new columns",
      _cols.index("Source") < _cols.index("Also Known As") < _cols.index("Possible Duplicate")
      < _cols.index("Parent Source") < _cols.index("Parent Confidence"),
      str(_cols[-7:]))
lic = xl.parse("Sources & Licence")
text = " ".join(lic["Details"].astype(str))
check("X3: export carries OpenStreetMap attribution and the boundary download date",
      "© OpenStreetMap contributors" in text and manifest["downloaded_at_utc"] in text)
check("X4: NOT_FOUND rows are blank in Parent Area (nothing invented)",
      str(df.iloc[-1]["Parent Confidence"]) == "NOT_FOUND" and pd.isna(df.iloc[-1]["Parent Area"]))
loaded = load_area_records(xlsx)
check("X5: Boundary Validator uses District as search context when Parent Area is blank",
      loaded[-1]["parent_area"] == "East Delhi" and "East Delhi" in loaded[-1]["query"], loaded[-1]["query"])
import frontend  # noqa: E402
q = frontend.read_locations_from_file(xlsx)
check("X6: Area Explorer file loader still reads every row and adds district context",
      len(q) == len(rows) and "East Delhi" in q[-1], q[-1])

check("P1: jarvis_maps.db, delhi data.xlsx and existing boundary files unchanged",
      all(_md5(p) == BEFORE[p] for p in PROTECTED))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
