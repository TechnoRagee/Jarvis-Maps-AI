"""
test_area_dedup.py
------------------
Phase 1 (A1-A3) tests: name keys, evidence-based merging, possible-duplicate flags,
audit trail, provenance, and Excel export compatibility with existing importers.
Run: python tests/test_area_dedup.py
"""
import os
import sys
import tempfile
import copy

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from utils.area_dedup import name_key, dedupe_records, merge_evidence, source_id, collect_audit

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


def rec(name, lat, lon, **kw):
    r = {"name": name, "latitude": lat, "longitude": lon, "source": kw.pop("source", "Google Maps"),
         "settlement_type": kw.pop("settlement_type", "locality"), "display_type": kw.pop("display_type", "Locality"),
         "district": kw.pop("district", "")}
    r.update(kw)
    return r


# ── A1: name keys ────────────────────────────────────────────────────────────
k = {n: name_key(n, "Delhi") for n in [
    "Mahavir Enclave Part 2", "mahavir enclave 2", "Mahaveer Enclave Part II", "Mahavir Enclave Pt. 2",
    "R K Puram", "Rama Krishna Puram", "RK Puram", "Ramakrishna Puram",
    "Block X", "Block 10", "Ashok nagar delhi", "South Delhi", "Greater Kailash II", "GK 2",
    "Kailash Apts", "Kailash Apartments", "Safdarjung Enclave", "Defence Colony"]}
check("A1a: Part 2 / 2 / Part II / Pt. 2 / Mahaveer share one key",
      len({k["Mahavir Enclave Part 2"], k["mahavir enclave 2"], k["Mahaveer Enclave Part II"], k["Mahavir Enclave Pt. 2"]}) == 1,
      k["Mahavir Enclave Part 2"])
check("A1b: R K / Rama Krishna / RK / Ramakrishna Puram share one key",
      len({k["R K Puram"], k["Rama Krishna Puram"], k["RK Puram"], k["Ramakrishna Puram"]}) == 1, k["RK Puram"])
check("A1c: 'Block X' is not turned into 'Block 10'", k["Block X"] != k["Block 10"], f"{k['Block X']} vs {k['Block 10']}")
check("A1d: trailing city dropped, district names kept",
      k["Ashok nagar delhi"] == "ashok nagar" and k["South Delhi"] == "south delhi",
      f"{k['Ashok nagar delhi']!r}, {k['South Delhi']!r}")
check("A1e: Greater Kailash II == GK 2", k["Greater Kailash II"] == k["GK 2"], k["GK 2"])
check("A1f: Apts == Apartments", k["Kailash Apts"] == k["Kailash Apartments"])
check("A1g: different names keep different keys", k["Safdarjung Enclave"] != k["Defence Colony"])

# ── A2: never merge on names alone ───────────────────────────────────────────
far = [rec("Defence Enclave", 28.6416, 77.2919), rec("Defence Enclave", 28.5397, 77.1331),
       rec("Defence Enclave", 28.5777, 77.0071)]
kept, audit = dedupe_records(copy.deepcopy(far), "Delhi")
check("A2a: three same-name places km apart are all kept", len(kept) == 3 and not audit, f"kept={len(kept)} audit={len(audit)}")

nocoord = [rec("Budh Vihar", 0, 0), rec("Budh Vihar", 28.7141, 77.0871)]
kept, audit = dedupe_records(copy.deepcopy(nocoord), "Delhi")
check("A2b: a record without coordinates is never merged", len(kept) == 2 and not audit)

dist_mismatch = [rec("Shiv Vihar", 28.6, 77.2, district="East Delhi"),
                 rec("Shiv Vihar", 28.6005, 77.2005, district="North East Delhi")]
kept, audit = dedupe_records(copy.deepcopy(dist_mismatch), "Delhi")
check("A2c: nearby points in different known districts are not merged", len(kept) == 2 and not audit)

type_mismatch = [rec("Kalkaji", 28.54, 77.26, settlement_type="society", display_type="Society"),
                 rec("Kalkaji", 28.5402, 77.2601, settlement_type="market_mandi", display_type="Commercial / Market")]
kept, audit = dedupe_records(copy.deepcopy(type_mismatch), "Delhi")
check("A2d: society and market with the same name are not merged", len(kept) == 2 and not audit)

# ── A2: proven duplicates are merged, with audit and provenance ──────────────
gm_url = "https://www.google.com/maps/place/X/data=!4m7!3m6!1s0x390d0:0xabc!8m2!3d28.1!4d77.1!19sChIJ_TEST_ID?x"
spell = [rec("Mahavir Enclave Part 2", 28.6010, 77.0700, google_maps_url=gm_url),
         rec("Mahaveer Enclave Part II", 28.6018, 77.0708)]
kept, audit = dedupe_records(copy.deepcopy(spell), "Delhi")
check("A2e: spelling variants 110 m apart are merged", len(kept) == 1 and len(audit) == 1,
      f"kept={len(kept)} rule={audit[0]['Rule'] if audit else None}")
check("A3a: Also Known As lists the other spelling", kept[0].get("also_known_as") == "Mahaveer Enclave Part II",
      repr(kept[0].get("also_known_as")))
check("A3b: kept record keeps its own source ID", source_id(kept[0]) == "gmaps:ChIJ_TEST_ID", source_id(kept[0]))

osm_poly = {"type": "Polygon", "coordinates": [[[77.20, 28.52], [77.23, 28.52], [77.23, 28.54], [77.20, 28.54], [77.20, 28.52]]]}
mixed = [rec("Saket", 28.5245, 77.2210, source="Google Maps",
             google_maps_url="https://www.google.com/maps/place/Saket/data=!19sChIJSAKET"),
         rec("Saket", 28.5300, 77.2150, source="OpenStreetMap", osm_id="relation/123", osm_type="relation",
             geometry=osm_poly, geometry_type="Polygon", polygon_status="FOUND")]
kept, audit = dedupe_records(copy.deepcopy(mixed), "Delhi")
check("A2f: Google point inside the OSM polygon is merged into the OSM record",
      len(kept) == 1 and kept[0]["source"] == "OpenStreetMap" and audit and audit[0]["Rule"] == "point_in_polygon",
      f"kept={[r['source'] for r in kept]} rule={audit[0]['Rule'] if audit else None}")
check("A2g: OSM geometry and ID preserved on the kept record",
      kept[0].get("geometry") == osm_poly and kept[0].get("osm_id") == "relation/123")
check("A3c: merged Google place ID recorded on the kept record and in the audit",
      kept[0].get("merged_source_ids") == "gmaps:ChIJSAKET" and audit[0]["Merged Source ID"] == "gmaps:ChIJSAKET",
      kept[0].get("merged_source_ids"))
check("A3d: audit row has the required fields",
      all(f in audit[0] for f in ("Kept Name", "Kept Source ID", "Merged Name", "Merged Source ID",
                                  "Distance (m)", "Rule", "Merged At")))
check("A3e: collect_audit finds audit rows carried by kept records", len(collect_audit(kept)) == 1)

# Two separate outlines with the same name are never merged on distance
poly_b = {"type": "Polygon", "coordinates": [[[77.24, 28.52], [77.26, 28.52], [77.26, 28.54], [77.24, 28.54], [77.24, 28.52]]]}
twin = [rec("DLF 5", 28.53, 77.215, source="OpenStreetMap", osm_id="relation/1", geometry=osm_poly),
        rec("DLF 5", 28.53, 77.250, source="OpenStreetMap", osm_id="relation/2", geometry=poly_b)]
kept, audit = dedupe_records(copy.deepcopy(twin), "Delhi")
check("A2h: two non-overlapping same-name outlines stay separate", len(kept) == 2 and not audit)

# A point just outside a same-name outline (imprecise pin) merges; one far outside does not
edge = [rec("Saket", 28.5300, 77.2150, source="OpenStreetMap", osm_id="relation/9", geometry=osm_poly),
        rec("Saket", 28.5410, 77.2150)]   # ~110 m north of the outline
far_out = [rec("Saket", 28.5300, 77.2150, source="OpenStreetMap", osm_id="relation/9", geometry=osm_poly),
           rec("Saket", 28.5450, 77.2150)]  # ~550 m north
k_e, a_e = dedupe_records(copy.deepcopy(edge), "Delhi")
k_f, a_f = dedupe_records(copy.deepcopy(far_out), "Delhi")
check("A2i: point 110 m outside a same-name outline merges (edge rule)",
      len(k_e) == 1 and a_e and a_e[0]["Rule"].startswith("near_polygon_edge"), a_e[0]["Rule"] if a_e else "no merge")
check("A2j: point 550 m outside a same-name outline is not merged", len(k_f) == 2 and not a_f)

# ── A3: possible duplicates are flagged, never merged ───────────────────────
near_miss = [rec("Kailash Apartments", 28.5000, 77.2000, settlement_type="society", display_type="Society"),
             rec("Kailash Apts", 28.5020, 77.2000, settlement_type="society", display_type="Society")]  # ~222 m
kept, audit = dedupe_records(copy.deepcopy(near_miss), "Delhi")
check("A3f: same-name societies 222 m apart (limit 150 m) are flagged, not merged",
      len(kept) == 2 and not audit and all(r.get("possible_duplicate") for r in kept),
      kept[0].get("possible_duplicate"))

similar = [rec("Sarvodaya Enclave", 28.5400, 77.2050), rec("Sarvodya Enclave", 28.5405, 77.2052)]
kept, audit = dedupe_records(copy.deepcopy(similar), "Delhi")
check("A3g: very similar but different names nearby are flagged, not merged",
      len(kept) == 2 and not audit and kept[0].get("possible_duplicate", "").startswith("Possible duplicate of"),
      kept[0].get("possible_duplicate"))

# ── General properties ───────────────────────────────────────────────────────
data = far + spell + mixed + near_miss
for _i, _r in enumerate(data):
    _r["_test_index"] = _i
k1, a1 = dedupe_records(copy.deepcopy(data), "Delhi")
k2, a2 = dedupe_records(copy.deepcopy(k1), "Delhi")
check("G1: running the pass twice merges nothing more (idempotent)", len(k2) == len(k1) and not a2,
      f"{len(k1)} -> {len(k2)}, second audit={len(a2)}")
idx_out = [r["_test_index"] for r in k1]
check("G2: kept records stay in their original order", idx_out == sorted(idx_out), str(idx_out))

# ── Excel export compatibility ───────────────────────────────────────────────
import pandas as pd
from utils.area_explorer import save_area_to_excel, _merge_area_dicts
from utils.area_boundary_validator import load_area_records

final, _ = dedupe_records(copy.deepcopy(data), "Delhi")
tmp = tempfile.mkdtemp()
xlsx = os.path.join(tmp, "areas.xlsx")
save_area_to_excel(final, xlsx)
xl = pd.ExcelFile(xlsx)
check("X1: data is the first sheet, audit is the second", xl.sheet_names[:2] == ["Sheet1", "Merge Audit"], str(xl.sheet_names))
df = xl.parse(0)
cols = list(df.columns)
check("X2: new columns appended after the original ones; 'Area Name' comes before them",
      cols.index("Source") < cols.index("Also Known As") < cols.index("Possible Duplicate")
      and cols.index("Area Name") < cols.index("Also Known As"),
      str(cols[-4:]))
check("X3: Merge Audit sheet has one row per merge", len(xl.parse("Merge Audit")) == len(collect_audit(final)),
      f"{len(xl.parse('Merge Audit'))} rows")
recs = load_area_records(xlsx)
check("X4: Boundary Validator still loads names and parents from the export",
      len(recs) == len(final) and recs[0]["name"] == final[0]["name"], f"{len(recs)} records")
import frontend
q = frontend.read_locations_from_file(xlsx)
check("X5: Area Explorer file loader still recognises the export", len(q) == len(final), f"{len(q)} queries")

# _merge_area_dicts keeps its contract (OSM first, proven duplicates only)
m = _merge_area_dicts([copy.deepcopy(mixed[1])], [copy.deepcopy(mixed[0]), rec("Hauz Khas", 28.549, 77.206)], "Delhi")
check("X6: _merge_area_dicts merges the proven Google duplicate and keeps other places",
      len(m) == 2 and m[0]["source"] == "OpenStreetMap", f"{[r['name'] for r in m]}")

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
