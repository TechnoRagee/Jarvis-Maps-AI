"""
test_area_identity.py
---------------------
Phase 3 (A4, A5) tests: deterministic Unique IDs, Display Names for same-name places,
identity-based merging, and the new export columns.
Run: python tests/test_area_identity.py
"""
import copy
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
os.environ.setdefault("JARVIS_GEO_CACHE_FILE", os.path.join(tempfile.mkdtemp(), "geo_cache_test.db"))

from utils.area_identity import unique_id, assign_unique_ids, assign_display_names, assign_identity, geohash  # noqa: E402
from utils.area_dedup import dedupe_records  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


GM = "https://www.google.com/maps/place/X/data=!4m7!3m6!1s0x390d0aa:0xabcDEF!8m2!3d28.1!4d77.1!19sChIJ_PLACE_1?x"
GM_FEATURE_ONLY = "https://www.google.com/maps/place/Y/data=!4m7!3m6!1s0x390d0bb:0x123ABC!8m2!3d28.2!4d77.2"

# ── A5: Unique IDs ───────────────────────────────────────────────────────────
check("A5a: OSM relation ID", unique_id({"osm_id": "relation/123"}) == "OSM-R-123")
check("A5b: OSM node / way IDs", unique_id({"osm_id": "node/5"}) == "OSM-N-5" and unique_id({"osm_id": "way/77"}) == "OSM-W-77")
check("A5c: numeric OSM ID with osm_type", unique_id({"osm_id": "42", "osm_type": "way"}) == "OSM-W-42")
check("A5d: Google place ID from the Maps URL", unique_id({"google_maps_url": GM}) == "GMP-ChIJ_PLACE_1")
check("A5e: Google feature ID when no place ID", unique_id({"maps_url": GM_FEATURE_ONLY}) == "GMF-0x390d0bb:0x123abc",
      unique_id({"maps_url": GM_FEATURE_ONLY}))
r = {"name": "Kailash Apartments", "latitude": 28.5502, "longitude": 77.2400}
u1, u2 = unique_id(dict(r)), unique_id(dict(r))
check("A5f: fallback ID is deterministic for the same record", u1 == u2 and u1.startswith("GEO-") and len(u1) == 16, u1)
check("A5g: fallback ID changes with the location cell",
      unique_id(dict(r, latitude=28.5602)) != u1)
check("A5h: fallback ID ignores spelling variants of the same name",
      unique_id(dict(r, name="Kailash Apts")) == u1)
check("A5i: no name and no coordinates -> no ID (nothing invented)", unique_id({"name": "", "latitude": 0}) == "")
check("A5j: geohash matches a known value", geohash(57.64911, 10.40744, 11) == "u4pruydqqvj", geohash(57.64911, 10.40744, 11))

recs = [{"osm_id": "node/1"}, {"osm_id": "node/1"}, {"osm_id": "node/2"}]
assign_unique_ids(recs)
check("A5k: rare collisions are disambiguated in record order",
      [x["unique_id"] for x in recs] == ["OSM-N-1", "OSM-N-1-2", "OSM-N-2"], str([x["unique_id"] for x in recs]))

# ── A4: Display Names ────────────────────────────────────────────────────────
recs = [
    {"name": "Defence Enclave", "parent_area": "Laxmi Nagar", "district": "East Delhi", "osm_id": "node/10"},
    {"name": "Defence Enclave", "parent_area": "Swasthya Vihar", "district": "East Delhi", "osm_id": "node/11"},
    {"name": "Defence Enclave", "parent_area": "", "district": "South West Delhi", "osm_id": "node/12"},
    {"name": "Budh Vihar", "parent_area": "Mandoli", "district": "North East Delhi", "osm_id": "node/20"},
    {"name": "Budh Vihar", "parent_area": "Mandoli", "district": "North East Delhi", "osm_id": "node/21"},
    {"name": "Saket", "parent_area": "", "district": "South Delhi", "osm_id": "relation/30"},
]
originals = [x["name"] for x in recs]
assign_identity(recs, "Delhi")
dn = [x["display_name"] for x in recs]
check("A4a: a unique name keeps its name as Display Name", dn[5] == "Saket")
check("A4b: same-name places get parent and district context",
      dn[0] == "Defence Enclave (Laxmi Nagar, East Delhi)" and dn[1] == "Defence Enclave (Swasthya Vihar, East Delhi)", dn[0])
check("A4c: only resolved context is used (no parent -> district only)", dn[2] == "Defence Enclave (South West Delhi)", dn[2])
check("A4d: identical context -> Unique ID appended to tell them apart",
      dn[3].endswith("[OSM-N-20]") and dn[4].endswith("[OSM-N-21]") and dn[3] != dn[4], f"{dn[3]} | {dn[4]}")
check("A4e: the original name is never changed", [x["name"] for x in recs] == originals)

# ── Identity-based merge and Unique IDs in duplicate references ─────────────
same_place = [{"name": "Sarita Vihar Pocket L", "latitude": 28.530, "longitude": 77.290, "source": "Google Maps",
               "settlement_type": "block", "google_maps_url": GM},
              {"name": "Pocket L, Sarita Vihar", "latitude": 28.5302, "longitude": 77.2903, "source": "Google Maps",
               "settlement_type": "block", "google_maps_url": GM}]
kept, audit = dedupe_records(copy.deepcopy(same_place), "Delhi")
check("A5l: two copies of the same Google place merge by identity (different names)",
      len(kept) == 1 and audit and audit[0]["Rule"] == "same_source_id"
      and kept[0]["also_known_as"] == "Pocket L, Sarita Vihar", audit[0]["Rule"] if audit else "no merge")
check("A5m: audit rows carry kept and merged Unique IDs",
      audit[0]["Kept Unique ID"] == "GMP-ChIJ_PLACE_1" and audit[0]["Merged Unique ID"] == "GMP-ChIJ_PLACE_1")

diff_ids = [{"name": "Shiv Vihar", "latitude": 28.70, "longitude": 77.28, "osm_id": "node/100", "source": "OpenStreetMap"},
            {"name": "Shiv Vihar", "latitude": 28.75, "longitude": 77.10, "osm_id": "node/200", "source": "OpenStreetMap"}]
kept, audit = dedupe_records(copy.deepcopy(diff_ids), "Delhi")
check("A5n: different OSM IDs with the same name far apart stay separate", len(kept) == 2 and not audit)

near_miss = [{"name": "Kailash Apartments", "latitude": 28.5000, "longitude": 77.2000, "settlement_type": "society",
              "osm_id": "way/1"},
             {"name": "Kailash Apts", "latitude": 28.5020, "longitude": 77.2000, "settlement_type": "society",
              "osm_id": "way/2"}]
kept, audit = dedupe_records(copy.deepcopy(near_miss), "Delhi")
check("A4f: Possible Duplicate refers to the other row by Unique ID",
      "OSM-W-2" in kept[0]["possible_duplicate"] and "OSM-W-1" in kept[1]["possible_duplicate"], kept[0]["possible_duplicate"])

# ── Export columns and importer compatibility ───────────────────────────────
import pandas as pd  # noqa: E402
from utils.area_explorer import save_area_to_excel  # noqa: E402
from utils.area_boundary_validator import load_area_records  # noqa: E402

xlsx = os.path.join(tempfile.mkdtemp(), "ids.xlsx")
for x in recs:
    x.setdefault("enrichment_status", "COMPLETE")
save_area_to_excel(recs, xlsx)
df = pd.read_excel(xlsx)
_c = list(df.columns)
check("X1: Display Name, Unique ID and Enrichment Status appended in order after the original columns",
      _c.index("Source") < _c.index("Display Name") < _c.index("Unique ID") < _c.index("Enrichment Status"),
      str(_c[-4:]))
check("X2: 'Area Name' keeps the original names", list(df["Area Name"]) == originals)
loaded = load_area_records(xlsx)
check("X3: Boundary Validator reads the original Area Name, not the Display Name",
      [x["name"] for x in loaded] == originals)

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
