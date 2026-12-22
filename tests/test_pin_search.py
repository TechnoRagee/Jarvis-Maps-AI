"""
test_pin_search.py
------------------
Phase 4 Stage 3 tests: Search By Pincode from validated official post-office points.
Synthetic directory in a temporary store; network and heavy search steps are stubbed.
Run: python tests/test_pin_search.py
"""
import csv
import hashlib
import os
import sqlite3
import sys
import tempfile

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

import utils.area_explorer as ae  # noqa: E402
import utils.pin_directory as pdir  # noqa: E402
from utils.pin_search import resolve_pin_search, describe, METHOD_OFFICIAL, METHOD_FALLBACK  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


class FakeResp:
    def __init__(self, payload, code=200):
        self._p, self.status_code = payload, code

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


net = {"calls": 0}


def fake_get(*a, **k):
    net["calls"] += 1
    return FakeResp([{"lat": "28.5245", "lon": "77.2066", "address": {"state": "Delhi", "ISO3166-2-lvl4": "IN-DL"}}])


real_get = ae.requests.get
ae.requests.get = fake_get

# ── No directory active: labelled Nominatim fallback ────────────────────────
b = resolve_pin_search("110017", "DL")
m = b["pin_search"]
check("N1: with no active directory, the Nominatim PIN search is used and labelled as a fallback",
      m["method"] == METHOD_FALLBACK and "no official PIN directory is active" in m["reason"] and b["bbox"] and net["calls"] == 1,
      describe(m))
check("N2: the fallback is not a PIN boundary either", b["polygon_geom"] is None)

# ── Synthetic official directory ────────────────────────────────────────────
HEADER = ["CircleName", "RegionName", "DivisionName", "OfficeName", "Pincode", "OfficeType", "Delivery",
          "District", "StateName", "Latitude", "Longitude"]


def o(name, pin, lat, lon, district="SOUTH"):
    return ["Delhi Circle", "Delhi", "South", name, pin, "PO", "Delivery", district, "DELHI", lat, lon]


rows = [o("Saket S.O", "110017", "28.5200", "77.2100"), o("Malviya Nagar S.O", "110017", "28.5300", "77.2150"),
        o("Hauz Khas S.O", "110016", "28.5500", "77.2000"), o("Swapped B.O", "110016", "77.2000", "28.5500"),
        o("No Point B.O", "110016", "NA", "NA"), o("Shared One B.O", "110016", "28.6000", "77.2000")]
rows += [o(f"Shared B.O {i}", "110030", "28.6000", "77.2000") for i in range(19)]
rows += [o("Near A", "110040", "28.7000", "77.1000"), o("Near B", "110040", "28.7050", "77.1050"),
         o("Near C", "110040", "28.7100", "77.1100"), o("Far Away", "110040", "28.5500", "77.3000")]   # inside Delhi, ~25 km away
rows += [o("Zero B.O", "110050", "0", "0"), o("Blank B.O", "110050", "", "")]
rows += [o("Mumbai Point B.O", "110060", "19.0760", "72.8777"), o("Real Delhi S.O", "110060", "28.6200", "77.2000")]
rows += [o("Rohini S.O", "110070", "28.7500", "77.1000"), o("Okhla S.O", "110070", "28.5200", "77.2500")]   # both inside Delhi, ~30 km apart
src = os.path.join(TMP, "directory.csv")
with open(src, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(HEADER)
    w.writerows(rows)
run = pdir.import_directory(src, source_url="https://www.data.gov.in/resource/all-india-pincode-directory-till-last-month",
                            downloaded_at="2026-12-22", licence_verified=True)
pdir.activate_run(run["run_id"])

# ── Official post-office points ─────────────────────────────────────────────
net["calls"] = 0
b = resolve_pin_search("110017")
m = b["pin_search"]
check("S1: a PIN with valid offices is searched around all of them (multiple offices)",
      m["method"] == METHOD_OFFICIAL and [x["office_name"] for x in m["offices_used"]] == ["Saket S.O", "Malviya Nagar S.O"]
      and net["calls"] == 0)
check("S2: the search area covers every used office plus the margin",
      b["bbox"] == [28.52 - 0.02, 77.21 - 0.02, 28.53 + 0.02, 77.215 + 0.02], str(b["bbox"]))
check("S3: never a PIN boundary: no polygon", b["polygon_geom"] is None)
check("S4: the postal district is not returned as the district", b["district"] == "")
check("S5: state comes from the offices when not given (DELHI -> DL)", b["state_code"] == "DL", b["state_code"])
check("S6: provenance names the directory run and download date",
      m["run_id"] == run["run_id"] and "downloaded 2026-12-22" in m["directory"] and "not a PIN boundary" in describe(m),
      describe(m))

b = resolve_pin_search("110016")
m = b["pin_search"]
ex = {x["office_name"]: x["coord_status"] for x in m["offices_excluded"]}
check("V1: only VALID offices are used; swapped, missing and shared ones are excluded with their status",
      [x["office_name"] for x in m["offices_used"]] == ["Hauz Khas S.O"]
      and ex == {"Swapped B.O": "SWAPPED", "No Point B.O": "MISSING", "Shared One B.O": "SUSPECT_SHARED"}, str(ex))
check("V2: swapped coordinates are not used even after swapping them back",
      b["bbox"] == [28.55 - 0.02, 77.20 - 0.02, 28.55 + 0.02, 77.20 + 0.02], str(b["bbox"]))

b = resolve_pin_search("110040")
m = b["pin_search"]
out = [x for x in m["offices_excluded"] if x["reason"].startswith("outlier_")]
check("V3: an office far from the PIN's other offices is excluded as an outlier (recorded)",
      [x["office_name"] for x in out] == ["Far Away"] and len(m["offices_used"]) == 3 and b["bbox"][2] < 28.75,
      str([(x["office_name"], x["reason"]) for x in out]))
check("V4: the directory itself is unchanged by outlier exclusion",
      [x["coord_status"] for x in pdir.lookup_pin("110040")] == ["VALID"] * 4)

b = resolve_pin_search("110060")
m = b["pin_search"]
check("V5: an office outside its own state's verified boundary is excluded, even with only 2 offices",
      [x["office_name"] for x in m["offices_used"]] == ["Real Delhi S.O"]
      and any(x["reason"] == "outside_stated_state_boundary_DL" for x in m["offices_excluded"]),
      str([(x["office_name"], x["reason"]) for x in m["offices_excluded"]]))
b = resolve_pin_search("110070")
check("V6: a search area wider than 25 km is flagged for review", b["pin_search"]["wide_area"] is True
      and max(b["pin_search"]["area_km"]) > 25, str(b["pin_search"]["area_km"]))
check("V7: a normal PIN is not flagged as wide", resolve_pin_search("110017")["pin_search"]["wide_area"] is False)

net["calls"] = 0
b = resolve_pin_search("110050")
check("F1: a listed PIN with no usable office point falls back to Nominatim, labelled",
      b["pin_search"]["method"] == METHOD_FALLBACK and "none of its post offices has a usable point" in b["pin_search"]["reason"]
      and len(b["pin_search"]["offices_excluded"]) == 2 and net["calls"] == 1, describe(b["pin_search"]))

net["calls"] = 0
b = resolve_pin_search("110099")
check("F2: a PIN not in the official directory gets no search area and no network call",
      b["bbox"] is None and b["pin_search"]["status"] == "NOT_IN_DIRECTORY" and net["calls"] == 0)
b = resolve_pin_search("1100")
check("F3: a malformed PIN gets no search area", b["bbox"] is None and b["pin_search"]["status"] == "MALFORMED")

# ── End to end through fetch_areas (harvest and Google steps stubbed) ───────
captured = {}


def fake_harvest(region_name, bbox, **kw):
    captured["bbox"], captured["region"] = list(bbox), region_name
    return [ae.AreaRecord(osm_id="node/1", name="Saket", settlement_type="suburb", display_type="Suburb",
                          latitude=28.525, longitude=77.212, state_code="DL", source="OpenStreetMap")], None


google_called = {"n": 0}


def fake_google(**kw):
    google_called["n"] += 1
    return []


real_harvest, real_google = ae.harvest_region_exhaustive, ae._run_google_maps_discovery
ae.harvest_region_exhaustive, ae._run_google_maps_discovery = fake_harvest, fake_google
try:
    res = ae.fetch_areas("110017", source="osm", location_type="Pincode", limit=None, log_callback=lambda m, l="info": None)
    expected_bbox = resolve_pin_search("110017")["bbox"]
    check("E1: fetch_areas searches the area built from the official post-office points",
          captured.get("bbox") == expected_bbox and captured.get("region") == "PIN 110017", str(captured))
    check("E2: every result records how its search area was built",
          res and res[0]["search_area_method"] == METHOD_OFFICIAL and "official post-office point" in res[0]["search_area_source"],
          res[0].get("search_area_source") if res else "no results")
    captured.clear()
    res2 = ae.fetch_areas("110099", source="hybrid", location_type="Pincode", limit=None, log_callback=lambda m, l="info": None)
    check("E3: a PIN not in the directory is not searched at all (no harvest, no Google fallback)",
          res2 == [] and "bbox" not in captured and google_called["n"] == 0)
finally:
    ae.harvest_region_exhaustive, ae._run_google_maps_discovery = real_harvest, real_google
    ae.requests.get = real_get

pdir.close_thread_connections()
check("P1: jarvis_maps.db content unchanged and other protected files byte-identical",
      (MAIN_BEFORE is None or _db_content(MAIN_DB) == MAIN_BEFORE) and all(_md5(p) == BEFORE[p] for p in PROTECTED))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
