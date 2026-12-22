"""
test_pin_directory.py
---------------------
Phase 4 Stage 1 tests: separate PIN directory store, provenance, official-source and licence
gates, verbatim original records, coordinate validation flags, multiple offices per PIN.
Uses a small synthetic file in the data.gov.in column layout (no real or third-party data).
Run: python tests/test_pin_directory.py
"""
import csv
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
TMP = tempfile.mkdtemp()
os.environ["JARVIS_PIN_DIRECTORY_FILE"] = os.path.join(TMP, "pin_directory_test.db")


def _md5(path):
    if not os.path.exists(path):
        return None
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _db_content(path):
    """Logical content of the main DB (tables + row counts), read-only."""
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

import utils.pin_directory as pd_  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


HEADER = ["CircleName", "RegionName", "DivisionName", "OfficeName", "Pincode", "OfficeType", "Delivery",
          "District", "StateName", "Latitude", "Longitude"]


def office(name, pin, lat, lon, district="SOUTH", state="DELHI", otype="PO"):
    return ["Delhi Circle", "Delhi Region", "Delhi South Division", name, pin, otype, "Delivery",
            district, state, lat, lon]


rows = [
    office("Saket S.O", "110017", "28.5245", "77.2066"),               # VALID
    office("Malviya Nagar S.O", "110017", "28.5355", "77.2090"),       # VALID, 2nd office same PIN
    office("Hauz Khas S.O", "110016", "NA", "NA"),                     # MISSING
    office("Blank B.O", "110016", "", ""),                             # MISSING
    office("Swapped S.O", "110019", "77.2500", "28.5500"),             # SWAPPED
    office("Abroad B.O", "110020", "51.5", "-0.12"),                   # OUTSIDE_INDIA
    office("Zero B.O", "110021", "0", "0"),                            # PLACEHOLDER
    office("One B.O", "110022", "1.0000000", "1.0000000"),             # PLACEHOLDER
    office("Garbage B.O", "110023", "abc", "77.1"),                    # INVALID
    office("Range B.O", "110024", "128.0", "77.1"),                    # INVALID (out of range)
] + [office(f"Shared B.O {i}", "110030", "28.6000", "77.2000", otype="BO") for i in range(20)]   # SUSPECT_SHARED

src = os.path.join(TMP, "All_India_Pincode_Directory_till_last_month.csv")
with open(src, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(HEADER)
    w.writerows(rows)

OFFICIAL = "https://www.data.gov.in/resource/all-india-pincode-directory-till-last-month"

# ── Read-only checks never create the store ─────────────────────────────────
_none = (pd_.get_active_run(), pd_.pin_exists("110017"), pd_.lookup_pin("110017"), pd_.list_runs(),
         pd_.active_pin_set()[0])
check("S0: lookups and checks before any import do not create pin_directory.db",
      _none == (None, None, [], [], None) and not os.path.exists(os.environ["JARVIS_PIN_DIRECTORY_FILE"]))

# ── Classification rules ─────────────────────────────────────────────────────
cases = {("28.5245", "77.2066"): "VALID", ("NA", "NA"): "MISSING", ("", ""): "MISSING",
         ("77.25", "28.55"): "SWAPPED", ("51.5", "-0.12"): "OUTSIDE_INDIA", ("0", "0"): "PLACEHOLDER",
         ("1.0000000", "1.0000000"): "PLACEHOLDER", ("abc", "77.1"): "INVALID", ("128", "77.1"): "INVALID"}
got = {k: pd_.classify_coordinates(*k)[0] for k in cases}
check("V1: every coordinate case gets the expected status", got == cases,
      str({k: v for k, v in got.items() if cases[k] != v}))
st, fl, la, lo = pd_.classify_coordinates("77.25", "28.55")
check("V2: swapped coordinates are flagged, never corrected", st == "SWAPPED" and (la, lo) == (77.25, 28.55))

# ── Source and licence gates ─────────────────────────────────────────────────
try:
    pd_.import_directory(src, source_url="https://raw.githubusercontent.com/x/pincodes/main/pincode.csv",
                         downloaded_at="2026-12-22")
    refused = False
except pd_.PinDirectoryError:
    refused = True
check("G1: a third-party source is refused for production", refused)
try:
    pd_.import_directory(src, source_url=OFFICIAL, downloaded_at="")
    no_date = False
except pd_.PinDirectoryError:
    no_date = True
check("G2: the download date is required", no_date)

test_run = pd_.import_directory(src, source_url="https://example.org/copy.csv", downloaded_at="2026-12-22",
                                allow_unofficial_for_testing=True)
check("G3: an unofficial file can only be stored as a TEST run", test_run["status"] == "TEST")
try:
    pd_.activate_run(test_run["run_id"])
    act_test = True
except pd_.PinDirectoryError:
    act_test = False
check("G4: a TEST run can never be activated", not act_test)

run = pd_.import_directory(src, source_url=OFFICIAL, downloaded_at="2026-12-22T10:00:00+05:30",
                           licence_reference="Gazette notification (to be verified)", licence_verified=False)
try:
    pd_.activate_run(run["run_id"])
    act_unverified = True
except pd_.PinDirectoryError:
    act_unverified = False
check("G5: an official run cannot be activated before the licence is verified", not act_unverified)
check("G6: nothing is active yet, so PIN checks report 'unknown' (None), not 'invalid'",
      pd_.get_active_run() is None and pd_.pin_exists("110017") is None)

run2 = pd_.import_directory(src, source_url=OFFICIAL, downloaded_at="2026-12-22T10:00:00+05:30",
                            licence_reference="GODL-India gazette notification", licence_verified=True)
pd_.activate_run(run2["run_id"])
active = pd_.get_active_run()
check("G7: an official, licence-verified run can be activated", active and active["run_id"] == run2["run_id"])

# ── Provenance and summary ───────────────────────────────────────────────────
sha = hashlib.sha256(open(src, "rb").read()).hexdigest()
check("P1: run records source URL, download date, file name and SHA-256",
      active["source_url"] == OFFICIAL and active["downloaded_at"].startswith("2026-12-22")
      and active["file_name"] == os.path.basename(src) and active["file_sha256"] == sha)
check("P2: run records the licence and the exact validation rules",
      active["licence_name"].startswith("Government Open Data License") and active["licence_verified"] == 1
      and active["rules"]["shared_point_threshold"] == 20 and active["rules"]["india_bbox"]["lat_max"] == 37.6)
cnt = active["summary"]["coord_status_counts"]
check("P3: summary counts each coordinate status",
      cnt == {"INVALID": 2, "MISSING": 2, "OUTSIDE_INDIA": 1, "PLACEHOLDER": 2, "SUSPECT_SHARED": 20,
              "SWAPPED": 1, "VALID": 2}, str(cnt))
check("P4: PIN counts in the summary", active["summary"]["pincodes"] == 9
      and active["summary"]["pincodes_with_valid_point"] == 1, str(active["summary"]))
rep = pd_.validation_report(run2["run_id"])
check("P5: validation report lists every flag that fired",
      rep["flag_counts"].get("lat_lon_swapped_candidate") == 1 and rep["flag_counts"].get("shared") == 20
      and rep["flag_counts"].get("missing_value") == 2, str(rep["flag_counts"]))

# ── Original records and lookups ─────────────────────────────────────────────
orig = pd_.original_record(run2["run_id"], 5)
check("O1: the original source row is stored verbatim", orig == dict(zip(HEADER, rows[4])), str(orig))
offices = pd_.lookup_pin("110017")
check("O2: all post offices of a PIN are returned (multiple offices per PIN)",
      [o["office_name"] for o in offices] == ["Saket S.O", "Malviya Nagar S.O"]
      and all(o["coord_status"] == "VALID" for o in offices))
check("O3: postal district is kept under its own name, not as 'district'",
      offices[0]["postal_district"] == "SOUTH" and "district" not in offices[0])
shared = pd_.lookup_pin("110030")
check("O4: suspiciously shared points are flagged with how many offices share them",
      len(shared) == 20 and all(o["coord_status"] == "SUSPECT_SHARED" and "shared_by_20_offices" in o["coord_flags"]
                                for o in shared))
check("O5: PIN existence: known PIN True, unknown PIN False, malformed False",
      pd_.pin_exists("110017") is True and pd_.pin_exists("999999") is False and pd_.pin_exists("1100") is False)
check("O6: spreadsheet-style PIN '110017.0' is recognised", pd_.pin_exists("110017.0") is True)

# ── Runs are immutable; re-import keeps history ──────────────────────────────
run3 = pd_.import_directory(src, source_url=OFFICIAL, downloaded_at="2027-01-22", licence_verified=True)
pd_.activate_run(run3["run_id"])
runs = {r["run_id"]: r["status"] for r in pd_.list_runs()}
check("R1: activating a new run supersedes the old one; nothing is deleted",
      runs[run2["run_id"]] == "SUPERSEDED" and runs[run3["run_id"]] == "ACTIVE" and runs[test_run["run_id"]] == "TEST"
      and len(pd_.lookup_pin("110017", run_id=run2["run_id"])) == 2, str(runs))

# ── Isolation ────────────────────────────────────────────────────────────────
conn = sqlite3.connect(os.environ["JARVIS_PIN_DIRECTORY_FILE"])
tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
conn.close()
check("I1: the directory store holds only its own tables",
      tables == {"import_runs", "offices_raw", "offices", "store_meta", "sqlite_sequence"}, str(tables))
os.environ.pop("JARVIS_PIN_DIRECTORY_FILE")
default = pd_.store_path()
os.environ["JARVIS_PIN_DIRECTORY_FILE"] = os.path.join(TMP, "pin_directory_test.db")
check("I2: default location is cache/pin_directory.db (not jarvis_maps.db)",
      default.replace("\\", "/").endswith("cache/pin_directory.db"), default)
pd_.close_thread_connections()
check("I3: jarvis_maps.db content unchanged and other protected files byte-identical",
      (MAIN_BEFORE is None or _db_content(MAIN_DB) == MAIN_BEFORE) and all(_md5(p) == BEFORE[p] for p in PROTECTED))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
