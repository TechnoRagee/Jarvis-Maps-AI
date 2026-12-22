"""
test_pin_validation.py
----------------------
Phase 4 Stage 2 tests: PIN existence validation on Area Explorer results (flag only).
Uses a synthetic directory in a temporary store; no real or third-party data.
Run: python tests/test_pin_validation.py
"""
import copy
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

import utils.pin_directory as pdir  # noqa: E402
from utils.pin_validation import validate_records, validate_changed  # noqa: E402
import utils.area_explorer as ae  # noqa: E402
import utils.area_enrichment as en  # noqa: E402
from utils.area_identity import assign_identity  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


def rec(name, pin, lat=28.55, lon=77.20, **kw):
    r = {"name": name, "postal_code": pin, "latitude": lat, "longitude": lon, "source": "Google Maps",
         "parent_area": "X", "district": "South Delhi", "osm_id": kw.pop("osm_id", None)}
    r.update(kw)
    return r


# ── No directory active: unknown, never "invalid" ───────────────────────────
recs = [rec("A", "110017"), rec("B", ""), rec("C", "12")]
counts = validate_records(recs)
check("N1: with no active directory, existing PINs are NO_DIRECTORY (unknown)",
      recs[0]["pin_validation"] == "NO_DIRECTORY" and recs[0]["pin_validation_source"] == "", str(counts))
check("N2: a record without a PIN is NO_PIN", recs[1]["pin_validation"] == "NO_PIN")

# ── Synthetic official directory (temporary store) ──────────────────────────
HEADER = ["CircleName", "RegionName", "DivisionName", "OfficeName", "Pincode", "OfficeType", "Delivery",
          "District", "StateName", "Latitude", "Longitude"]
rows = [["Delhi Circle", "Delhi", "South", "Saket S.O", "110017", "PO", "Delivery", "SOUTH", "DELHI", "28.52", "77.21"],
        ["Delhi Circle", "Delhi", "South", "Malviya Nagar S.O", "110017", "PO", "Delivery", "SOUTH", "DELHI", "28.53", "77.21"],
        ["Delhi Circle", "Delhi", "South", "Hauz Khas S.O", "110016", "PO", "Delivery", "SOUTH", "DELHI", "NA", "NA"],
        ["Delhi Circle", "Delhi", "New Delhi", "Connaught Place S.O", "110001", "PO", "Delivery", "NEW DELHI", "DELHI", "28.63", "77.22"]]
src = os.path.join(TMP, "directory.csv")
with open(src, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(HEADER)
    w.writerows(rows)
run = pdir.import_directory(src, source_url="https://www.data.gov.in/resource/all-india-pincode-directory-till-last-month",
                            downloaded_at="2026-12-22", licence_verified=True, licence_reference="test")
pdir.activate_run(run["run_id"])

recs = [rec("Saket Block", "110017"), rec("Hauz Khas Village", "110016.0"), rec("Unknown PIN", "110099"),
        rec("Bad PIN", "11001"), rec("Text PIN", "abc"), rec("No PIN", ""), rec("Nan PIN", float("nan")),
        rec("Spaced", "110 001")]
before_pins = [r["postal_code"] for r in recs]
counts = validate_records(recs)
v = {r["name"]: r["pin_validation"] for r in recs}
check("V1: PIN in the directory -> VALID", v["Saket Block"] == "VALID")
check("V2: spreadsheet '110016.0' and spaced '110 001' are recognised (VALID)",
      v["Hauz Khas Village"] == "VALID" and v["Spaced"] == "VALID", str(v))
check("V3: a PIN whose only office has no coordinates still exists (existence ≠ location)",
      v["Hauz Khas Village"] == "VALID")
check("V4: well-formed PIN not listed -> NOT_IN_DIRECTORY", v["Unknown PIN"] == "NOT_IN_DIRECTORY")
check("V5: not 6 digits / not a number -> MALFORMED", v["Bad PIN"] == "MALFORMED" and v["Text PIN"] == "MALFORMED")
check("V6: blank or NaN PIN -> NO_PIN", v["No PIN"] == "NO_PIN" and v["Nan PIN"] == "NO_PIN")
check("V7: the record's PIN is never changed", [r["postal_code"] for r in recs][:6] == before_pins[:6]
      and recs[7]["postal_code"] == "110 001")
check("V8: each checked result names the directory run, download date and checksum",
      recs[0]["pin_validation_run"] == run["run_id"] and "downloaded 2026-12-22" in recs[0]["pin_validation_source"]
      and "sha256" in recs[0]["pin_validation_source"] and recs[0]["pin_validated_at"], recs[0]["pin_validation_source"])
check("V9: NO_PIN results carry no directory source (nothing was checked)",
      recs[5]["pin_validation_source"] == "" and recs[5]["pin_validation_run"] is None)
check("V10: counts per result", counts == {"VALID": 3, "NOT_IN_DIRECTORY": 1, "MALFORMED": 2, "NO_PIN": 2}, str(counts))

# ── Never assigns a PIN ─────────────────────────────────────────────────────
blank = [rec("Near Saket", "", lat=28.5201, lon=77.2101)]       # 10 m from the Saket office
validate_records(blank)
check("A1: a record next to a post office is NOT given that office's PIN",
      blank[0]["postal_code"] == "" and blank[0]["pin_validation"] == "NO_PIN")

# ── Search final pass and background lookups ────────────────────────────────
final = ae._finalize_area_results([ae._normalize_gmaps_result(
    {"name": "Test Apartments", "latitude": 28.6315, "longitude": 77.2167}, "Delhi", "DL")],
    "Delhi", lambda m, l="info": None, state_code="DL", background_enrichment=True)
check("F1: the search's final pass sets PIN Validation on every result",
      final[0]["pin_validation"] == "NO_PIN", final[0].get("pin_validation"))

rows2 = [rec("Lookup Me", "", osm_id="node/1", parent_area="", lat=28.52, lon=77.21)]
assign_identity(rows2, "Delhi")
en.mark_initial_status(rows2, True)
validate_records(rows2)
upd = {rows2[0]["unique_id"]: {"enrichment_status": "COMPLETE", "lookup_attempted": True,
                               "fill": {"postal_code": ("110017", {})}}}
changed = en.apply_updates(rows2, upd)
validate_changed(rows2, changed)
check("F2: a PIN filled by a background lookup is then checked (VALID)",
      rows2[0]["postal_code"] == "110017" and rows2[0]["pin_validation"] == "VALID")

# ── Export column and importer compatibility ────────────────────────────────
import pandas as pd  # noqa: E402
from utils.area_boundary_validator import load_area_records  # noqa: E402

assign_identity(recs, "Delhi")
xlsx = os.path.join(TMP, "pins.xlsx")
ae.save_area_to_excel(recs, xlsx)
df = pd.read_excel(xlsx, dtype=str)
check("X1: 'PIN Validation' column appended after the earlier columns",
      list(df.columns).index("Source") < list(df.columns).index("Enrichment Status") < list(df.columns).index("PIN Validation"),
      str(list(df.columns)[-3:]))
check("X2: exported values match", list(df["PIN Validation"].fillna("")) == [r["pin_validation"] for r in recs])
check("X3: the exported PIN column is unchanged", list(df["Postal Code"].fillna("")) ==
      ["110017", "110016.0", "110099", "11001", "abc", "", "", "110 001"], str(list(df["Postal Code"].fillna(""))))
check("X4: Boundary Validator still loads the export", len(load_area_records(xlsx)) == len(recs))

# ── A different active run changes the answer (cache follows activation) ────
rows3 = [r[:] for r in rows] + [["Delhi Circle", "Delhi", "South", "New Office", "110099", "PO", "Delivery", "SOUTH", "DELHI", "28.5", "77.2"]]
src2 = os.path.join(TMP, "directory2.csv")
with open(src2, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(HEADER)
    w.writerows(rows3)
run2 = pdir.import_directory(src2, source_url="https://data.gov.in/x", downloaded_at="2027-01-22", licence_verified=True)
pdir.activate_run(run2["run_id"])
again = [rec("Unknown PIN", "110099")]
validate_records(again)
check("C1: after activating a newer run, results use it (and record its run ID)",
      again[0]["pin_validation"] == "VALID" and again[0]["pin_validation_run"] == run2["run_id"])

pdir.close_thread_connections()
check("P1: jarvis_maps.db content unchanged and other protected files byte-identical",
      (MAIN_BEFORE is None or _db_content(MAIN_DB) == MAIN_BEFORE) and all(_md5(p) == BEFORE[p] for p in PROTECTED))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
