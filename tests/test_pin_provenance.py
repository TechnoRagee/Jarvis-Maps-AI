"""
test_pin_provenance.py
----------------------
Phase 4 Stage 4 tests: source provenance and GODL-India attribution in Excel, KML and
GeoJSON exports. Synthetic directory in a temporary store; no real or third-party data.
Run: python tests/test_pin_provenance.py
"""
import csv
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
TMP = tempfile.mkdtemp()
os.environ["JARVIS_PIN_DIRECTORY_FILE"] = os.path.join(TMP, "pin_directory_test.db")
os.environ["JARVIS_GEO_CACHE_FILE"] = os.path.join(TMP, "geo_cache_test.db")


def _md5(path):
    if not os.path.exists(path):
        return None
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _db_content(path):
    import pathlib
    c = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)  # immutable: no -wal/-shm next to jarvis_maps.db
    t = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    out = {x: c.execute(f"SELECT COUNT(*) FROM [{x}]").fetchone()[0] for x in t}
    c.close()
    return out


MAIN_DB = os.path.join(ROOT, "jarvis_maps.db")
MAIN_BEFORE = _db_content(MAIN_DB) if os.path.exists(MAIN_DB) else None
PROTECTED = [os.path.join(ROOT, p) for p in ("delhi data.xlsx", "boundaries/districts/DL.json",
                                              "boundaries/states/DL.json", "boundaries/admin/DL/districts.geojson")]
BEFORE = {p: _md5(p) for p in PROTECTED}

import pandas as pd  # noqa: E402
import utils.area_explorer as ae  # noqa: E402
import utils.pin_directory as pdir  # noqa: E402
from utils.pin_validation import validate_records  # noqa: E402
from utils.area_identity import assign_identity  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


def rec(name, pin, **kw):
    r = {"name": name, "postal_code": pin, "latitude": 28.55, "longitude": 77.20, "source": "Google Maps",
         "state_code": "DL", "parent_area": "X", "district": "South Delhi", "osm_id": kw.pop("osm_id", None)}
    r.update(kw)
    return r


def export_all(records, tag):
    x, k, g = (os.path.join(TMP, f"{tag}.{e}") for e in ("xlsx", "kml", "geojson"))
    ae.save_area_to_excel(records, x)
    ae.save_area_to_kml(records, k)
    ae.save_area_to_geojson(records, g)
    lic = pd.read_excel(x, sheet_name="Sources & Licence")
    return x, k, g, dict(zip(lic["Item"], lic["Details"].astype(str))), " ".join(lic["Details"].astype(str))


# ── No directory active ─────────────────────────────────────────────────────
recs = [rec("A", "110017", osm_id="node/1"), rec("B", "", osm_id="node/2")]
validate_records(recs)
assign_identity(recs, "Delhi")
x, k, g, items, text = export_all(recs, "nodir")
check("N1: without a directory, the export says PIN existence was not checked",
      "PIN Validation" in items and "not checked" in items["PIN Validation"])
check("N2: no PIN directory attribution is claimed when none was used",
      not any(i.startswith("All India PIN Directory") for i in items))

# ── Synthetic official directory: two runs, records use only the second ─────
HEADER = ["CircleName", "RegionName", "DivisionName", "OfficeName", "Pincode", "OfficeType", "Delivery",
          "District", "StateName", "Latitude", "Longitude"]
src = os.path.join(TMP, "directory.csv")
with open(src, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(HEADER)
    w.writerow(["Delhi Circle", "Delhi", "South", "Saket S.O", "110017", "PO", "Delivery", "SOUTH", "DELHI", "28.52", "77.21"])
    w.writerow(["Delhi Circle", "Delhi", "South", "Malviya Nagar S.O", "110017", "PO", "Delivery", "SOUTH", "DELHI", "28.53", "77.21"])
    w.writerow(["Delhi Circle", "Delhi", "South", "No Point B.O", "110016", "BO", "Delivery", "SOUTH", "DELHI", "NA", "NA"])
URL = "https://www.data.gov.in/resource/all-india-pincode-directory-till-last-month"
old = pdir.import_directory(src, source_url=URL, downloaded_at="2026-11-01", licence_verified=True,
                            licence_reference="GODL-India gazette (test)")
pdir.activate_run(old["run_id"])
run = pdir.import_directory(src, source_url=URL, downloaded_at="2026-12-22", licence_verified=True,
                            licence_reference="GODL-India gazette (test)")
pdir.activate_run(run["run_id"])
sha = hashlib.sha256(open(src, "rb").read()).hexdigest()

recs = [rec("Saket Block", "110017", osm_id="node/10"), rec("Unknown", "110099", osm_id="node/11"),
        rec("No PIN Place", "", osm_id="node/12")]
validate_records(recs)
assign_identity(recs, "Delhi")
x, k, g, items, text = export_all(recs, "withdir")
key = f"All India PIN Directory (run {run['run_id']})"
check("A1: the run used is attributed: provider, platform, dataset URL and GODL-India",
      key in items and "Department of Posts, Ministry of Communications, Government of India" in items[key]
      and "data.gov.in" in items[key] and URL in items[key] and "GODL-India" in items[key], items.get(key, "")[:120])
check("A2: GODL notices are included: no endorsement, no warranty, no guarantee of updates",
      all(s in items[key] for s in ("does not endorse", "without warranty", "does not guarantee continued supply")))
prov = items.get(f"PIN Directory provenance (run {run['run_id']})", "")
check("A3: provenance: download date, import time, file name, SHA-256, row count, licence verified",
      "Downloaded 2026-12-22" in prov and sha in prov and "directory.csv" in prov and "3 post-office rows" in prov
      and "licence verified" in prov and "GODL-India gazette (test)" in prov, prov[:160])
check("A4: the coordinate checks and rules of that run are listed",
      "MISSING: 1" in items.get(f"PIN Directory coordinate checks (run {run['run_id']})", "")
      and "shared_point_threshold" in items.get(f"PIN Directory coordinate checks (run {run['run_id']})", ""))
check("A5: only runs actually used are listed (the superseded run is not)",
      f"All India PIN Directory (run {old['run_id']})" not in items)
check("A6: the usage notice states PINs are never assigned, points are not boundaries, postal districts unused",
      all(s in items.get("PIN data usage", "") for s in ("never assigned", "not PIN", "not used as administrative districts")))
check("A7: OpenStreetMap attribution is still present", "© OpenStreetMap contributors" in text)

df = pd.read_excel(x, dtype=str)
cols = list(df.columns)
check("X1: 'PIN Validation Source' and 'Search Area Source' appended at the end",
      cols[-3:] == ["PIN Validation", "PIN Validation Source", "Search Area Source"], str(cols[-3:]))
check("X2: each checked row names its directory run; unchecked rows are blank",
      f"run {run['run_id']}" in df["PIN Validation Source"].iloc[0] and pd.isna(df["PIN Validation Source"].iloc[2]))

# ── PIN search results (search steps stubbed) ───────────────────────────────
def fake_harvest(region_name, bbox, **kw):
    return [ae.AreaRecord(osm_id="node/50", name="Saket", settlement_type="suburb", display_type="Suburb",
                          latitude=28.525, longitude=77.212, state_code="DL", source="OpenStreetMap")], None


real_h = ae.harvest_region_exhaustive
ae.harvest_region_exhaustive = fake_harvest
try:
    res = ae.fetch_areas("110017", source="osm", location_type="Pincode", limit=None, log_callback=lambda m, l="info": None)
finally:
    ae.harvest_region_exhaustive = real_h
x2, k2, g2, items2, _ = export_all(res, "pinsearch")
df2 = pd.read_excel(x2, dtype=str)
check("S1: PIN search results carry their search-area source into the export",
      "official post-office point" in df2["Search Area Source"].iloc[0] and "not a PIN boundary" in df2["Search Area Source"].iloc[0])
check("S2: a run used only for the search area (no PIN on the row) is still attributed",
      f"All India PIN Directory (run {run['run_id']})" in items2)

fb = [dict(rec("Fallback Place", "", osm_id="node/60"), search_area_method="nominatim_postalcode_fallback",
           search_area_source="PIN 110016: Nominatim postal-code search (...)")]
validate_records(fb)
_, _, _, items3, _ = export_all(fb, "fallback")
check("S3: a Nominatim fallback search is noted (OpenStreetMap / ODbL, not a PIN boundary)",
      "PIN search area" in items3 and "Nominatim" in items3["PIN search area"] and "not a" in items3["PIN search area"])
ghost = [dict(rec("Ghost", "110017", osm_id="node/70"), pin_validation="VALID", pin_validation_run=999)]
_, _, _, items4, _ = export_all(ghost, "ghost")
check("S4: a run whose metadata is missing is reported as unavailable, not invented",
      items4.get("All India PIN Directory (run 999)") == "Run metadata is not available on this computer.")

# ── KML and GeoJSON ─────────────────────────────────────────────────────────
tree = ET.parse(k)
ns = {"k": "http://www.opengis.net/kml/2.2"}
doc_desc = tree.getroot().find("k:Document/k:description", ns).text
pm_desc = tree.getroot().find("k:Document/k:Placemark/k:description", ns).text
check("K1: KML is valid XML and its document description carries the attribution",
      "GODL-India" in doc_desc and "OpenStreetMap" in doc_desc and URL in doc_desc)
check("K2: each KML placemark shows its PIN and validation result", "PIN: 110017 (VALID)" in pm_desc, pm_desc)
gj = json.load(open(g, encoding="utf-8"))
check("G1: GeoJSON carries the attribution as a 'sources' member and stays a FeatureCollection",
      gj["type"] == "FeatureCollection" and any("GODL-India" in s["Details"] for s in gj["sources"]))
check("G2: GeoJSON feature properties include PIN validation and its source",
      gj["features"][0]["properties"]["pin_validation"] == "VALID"
      and f"run {run['run_id']}" in gj["features"][0]["properties"]["pin_validation_source"])

# ── Importer compatibility ──────────────────────────────────────────────────
from utils.area_boundary_validator import load_area_records  # noqa: E402
import frontend  # noqa: E402
check("C1: Boundary Validator and the Area Explorer file loader still read the export",
      len(load_area_records(x)) == len(recs) and len(frontend.read_locations_from_file(x)) == len(recs))

pdir.close_thread_connections()
check("P1: jarvis_maps.db content unchanged and other protected files byte-identical",
      (MAIN_BEFORE is None or _db_content(MAIN_DB) == MAIN_BEFORE) and all(_md5(p) == BEFORE[p] for p in PROTECTED))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
