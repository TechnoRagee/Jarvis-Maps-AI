"""
test_area_enrichment.py
-----------------------
Phase 3 (B4, B5, D5) tests: grouped lookups, background worker, Stop / Resume, failure
retry, network limit, cache reuse, fill-only updates, export during enrichment, and the
non-blocking search path. No real network calls are made.
Run: python tests/test_area_enrichment.py
"""
import copy
import hashlib
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
os.environ["JARVIS_GEO_CACHE_FILE"] = os.path.join(tempfile.mkdtemp(), "geo_cache_test.db")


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

import utils.area_enrichment as en  # noqa: E402
import utils.area_explorer as ae  # noqa: E402
from utils.area_identity import assign_identity  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


def row(name, lat, lon, **kw):
    r = {"name": name, "latitude": lat, "longitude": lon, "source": "Google Maps", "parent_area": "",
         "district": "", "postal_code": "", "tehsil": "", "osm_id": kw.pop("osm_id", None)}
    r.update(kw)
    return r


def make_records():
    recs = [
        row("Alpha Apartments", 28.53010, 77.29010, osm_id="node/1"),   # cell A
        row("Beta Apartments", 28.53050, 77.29050, osm_id="node/2"),    # cell A (~60 m away)
        row("Gamma Apartments", 28.53090, 77.29080, osm_id="node/3",    # cell A, HIGH parent + boundary district
            parent_area="Sarita Vihar", parent_confidence="HIGH", parent_source="OSM polygon containment: Sarita Vihar",
            district="South East Delhi", district_source="OSM district boundary"),
        row("Delta Apartments", 28.60010, 77.20010, osm_id="node/4"),   # cell B
        row("Epsilon Apartments", 28.70010, 77.10010, osm_id="node/5"),  # cell C
        row("Complete Place", 28.61000, 77.21000, osm_id="node/6", parent_area="Gole Market",
            district="New Delhi", postal_code="110001"),               # nothing missing
        row("No Coords", 0, 0, osm_id="node/7"),
    ]
    assign_identity(recs, "Delhi")
    return recs


FIELDS = {"suburb": "Jasola", "district": "South East Delhi", "tehsil": "Defence Colony", "postcode": "110025",
          "city": "Delhi", "state": "Delhi", "subdistrict": ""}


class FakeLookup:
    def __init__(self, fields=FIELDS, ok=True, network=True, delay=0.0, on_call=None):
        self.calls, self.fields, self.ok, self.network, self.delay, self.on_call = [], fields, ok, network, delay, on_call

    def __call__(self, lat, lon, step=en.GROUP_STEP_DEG):
        self.calls.append((lat, lon))
        if self.delay:
            time.sleep(self.delay)
        if self.on_call:
            self.on_call(len(self.calls))
        return (dict(self.fields) if self.ok else None), self.network, self.ok


def run_worker(recs, lookup, **kw):
    got = {}
    lock = threading.Lock()

    def on_updates(batch):
        with lock:
            got.update(batch)

    kw.setdefault("failure_backoff_s", 0)
    w = en.EnrichmentWorker(recs, on_updates, lookup=lookup, rate_limit_s=0, batch_interval_s=0, **kw)
    w.start()
    w.join(10)
    return w, got


# ── Status and planning ──────────────────────────────────────────────────────
recs = make_records()
n = en.mark_initial_status(recs, background=True)
st = {r["name"]: r["enrichment_status"] for r in recs}
check("S1: rows missing Parent Area / District are PENDING; a missing PIN alone is not (opt-in)",
      n == 4 and st["Alpha Apartments"] == "PENDING" and st["Gamma Apartments"] == "COMPLETE"
      and st["Complete Place"] == "COMPLETE" and st["No Coords"] == "COMPLETE", str(st))
check("S3: the per-run online lookup limit is 500", en.MAX_NETWORK_CALLS == 500)
r3 = make_records()
n3 = en.mark_initial_status(r3, background=True, include_pin=True)
check("S4: with PIN lookups on, a row missing only its PIN is PENDING too",
      n3 == 5 and r3[2]["enrichment_status"] == "PENDING", f"{n3}")
r2 = make_records()
en.mark_initial_status(r2, background=False)
check("S2: without background lookups, incomplete rows are NOT_RUN", r2[0]["enrichment_status"] == "NOT_RUN")
jobs = en.plan_jobs(recs)
check("B4a: rows in the same ~330 m cell share one lookup (4 rows -> 3 cells)",
      len(jobs) == 3 and sorted(len(j["rows"]) for j in jobs) == [1, 1, 2] if len(jobs) == 3 else False,
      f"{len(jobs)} jobs, sizes {[len(j['rows']) for j in jobs]}")

# ── Full run: fill-only updates, provenance, statuses ───────────────────────
recs = make_records()
en.mark_initial_status(recs, background=True, include_pin=True)
before = copy.deepcopy(recs)
lk = FakeLookup()
w, updates = run_worker(recs, lk, include_pin=True)
check("B5a: the worker never modifies the records itself", recs == before)
check("B4b: one lookup per cell", len(lk.calls) == 3, f"{len(lk.calls)} calls")
changed = en.apply_updates(recs, updates)
by = {r["name"]: r for r in recs}
a = by["Alpha Apartments"]
check("B5b: blank fields are filled with their source",
      a["parent_area"] == "Jasola" and a["parent_confidence"] == "LOW" and "Nominatim" in a["parent_source"]
      and a["postal_code"] == "110025" and a["district"] == "South East Delhi" and "Nominatim" in a["district_source"],
      f"{a['parent_area']} / {a['parent_source']}")
g = by["Gamma Apartments"]
check("B5c: HIGH parent and boundary district are never overwritten; only the PIN is filled",
      g["parent_area"] == "Sarita Vihar" and g["parent_confidence"] == "HIGH"
      and g["district_source"] == "OSM district boundary" and g["postal_code"] == "110025")
check("B5d: processed rows are COMPLETE", all(by[n]["enrichment_status"] == "COMPLETE" for n in
      ("Alpha Apartments", "Beta Apartments", "Gamma Apartments", "Delta Apartments", "Epsilon Apartments")))
check("B5e: summary counts rows, cells and network calls",
      w.summary["rows"] == 5 and w.summary["cells"] == 3 and w.summary["network_calls"] == 3 and w.summary["COMPLETE"] == 5,
      str(w.summary))

recs = make_records()
en.mark_initial_status(recs, True)
_, upd = run_worker(recs, FakeLookup(fields={"suburb": "", "district": "", "tehsil": "", "postcode": ""}))
en.apply_updates(recs, upd)
check("B5f: when the provider has no value the field stays blank (nothing invented), row COMPLETE",
      recs[0]["postal_code"] == "" and recs[0]["parent_area"] == "" and recs[0]["enrichment_status"] == "COMPLETE")

recs = make_records()
en.mark_initial_status(recs, True)
_, upd = run_worker(recs, FakeLookup(fields=dict(FIELDS, suburb="Alpha Apartments")))
en.apply_updates(recs, upd)
check("B5g: a suburb equal to the place's own name is not used as its parent", recs[0]["parent_area"] == "")

# ── PIN opt-in ──────────────────────────────────────────────────────────────
recs = make_records()
en.mark_initial_status(recs, background=True)            # PIN lookups off
_, upd = run_worker(recs, FakeLookup())
en.apply_updates(recs, upd)
gm_ = {r["name"]: r for r in recs}
check("PIN1: with PIN lookups off, a row missing only its PIN is not looked up",
      gm_["Gamma Apartments"]["postal_code"] == "" and en.pending_count(recs) == 0)
check("PIN2: a PIN in a response fetched anyway (for Parent Area) is still filled",
      gm_["Alpha Apartments"]["postal_code"] == "110025")
check("PIN3: switching PIN lookups on later queues the PIN-only rows once",
      en.pending_count(recs, include_pin=True) == 1, str(en.pending_count(recs, include_pin=True)))
lk_pin = FakeLookup()
_, upd = run_worker(recs, lk_pin, include_pin=True)
en.apply_updates(recs, upd)
check("PIN4: ...they are then looked up and not queued again",
      gm_["Gamma Apartments"]["postal_code"] == "110025" and len(lk_pin.calls) == 1
      and en.pending_count(recs, include_pin=True) == 0, f"{len(lk_pin.calls)} call(s)")
nopin = make_records()
en.mark_initial_status(nopin, background=True)
_, upd = run_worker(nopin, FakeLookup(fields=dict(FIELDS, postcode="")), include_pin=False)
en.apply_updates(nopin, upd)
check("PIN5: rows looked up without a PIN in the response are not re-queued for PIN later",
      en.pending_count(nopin, include_pin=True) == 1, str(en.pending_count(nopin, include_pin=True)))

# ── Stop and Resume ──────────────────────────────────────────────────────────
recs = make_records()
en.mark_initial_status(recs, True)
holder = {}
lk1 = FakeLookup(on_call=lambda n: holder["w"].stop() if n == 1 else None)
got = {}
w = en.EnrichmentWorker(recs, got.update, lookup=lk1, rate_limit_s=0, batch_interval_s=0)
holder["w"] = w
w.start()
w.join(10)
en.apply_updates(recs, got)
statuses = sorted(r["enrichment_status"] for r in recs if r["name"] not in ("Complete Place", "No Coords"))
done_rows = [r for r in recs if r.get("lookup_attempted")]   # rows actually looked up before Stop
check("B5h: Stop finishes the current cell, marks the rest STOPPED, keeps completed rows",
      len(lk1.calls) == 1 and "STOPPED" in statuses and done_rows and all(r["postal_code"] == "110025" for r in done_rows)
      and w.summary["stopped"], f"{statuses}")
lk2 = FakeLookup()
w2, got2 = run_worker(recs, lk2)
en.apply_updates(recs, got2)
check("B5i: Resume only looks up the cells that were not done",
      len(lk2.calls) == 3 - 1 and all(r["enrichment_status"] == "COMPLETE" for r in recs), f"{len(lk2.calls)} calls")
check("B5j: completed rows from before the stop are unchanged by resume", all(r["postal_code"] == "110025" for r in done_rows))

# ── Failure retry and network limit ─────────────────────────────────────────
recs = make_records()
en.mark_initial_status(recs, True)
w, got = run_worker(recs, FakeLookup(ok=False))
en.apply_updates(recs, got)
check("B5k: failed lookups are FAILED and leave fields blank",
      all(r["enrichment_status"] == "FAILED" for r in recs if r["name"] in ("Alpha Apartments", "Delta Apartments"))
      and recs[0]["postal_code"] == "")
_, got = run_worker(recs, FakeLookup())
en.apply_updates(recs, got)
check("B5l: Resume retries FAILED rows", recs[0]["enrichment_status"] == "COMPLETE" and recs[0]["postal_code"] == "110025")

recs = make_records()
en.mark_initial_status(recs, True)
w, got = run_worker(recs, FakeLookup(), max_network_calls=1)
en.apply_updates(recs, got)
check("B5m: beyond the network limit rows are SKIPPED_LIMIT (resumable)",
      w.summary["SKIPPED_LIMIT"] > 0 and en.pending_count(recs) == w.summary["SKIPPED_LIMIT"], str(w.summary))

# ── Cache reuse with the real lookup (fake HTTP) ────────────────────────────
calls = {"n": 0}


class FakeResp:
    status_code = 200

    def json(self):
        return {"address": {"suburb": "Jasola", "postcode": "110025", "state_district": "South East Delhi"}}


real_get = ae.requests.get
import requests  # noqa: E402
real_req_get = requests.get
requests.get = ae.requests.get = lambda *a, **k: (calls.__setitem__("n", calls["n"] + 1), FakeResp())[1]
try:
    f1, net1, ok1 = en.default_lookup(28.53010, 77.29010)
    f2, net2, ok2 = en.default_lookup(28.53090, 77.29080)      # same ~330 m cell
finally:
    requests.get = real_req_get
    ae.requests.get = real_get
check("B4c: the second point in the same cell is served from geo_cache.db",
      net1 and not net2 and calls["n"] == 1 and f2 == f1 and f1["postcode"] == "110025", f"network calls={calls['n']}")

# ── Export while the worker is running ───────────────────────────────────────
import pandas as pd  # noqa: E402

many = [row(f"Place {i}", 28.40 + i * 0.01, 77.00 + i * 0.01, osm_id=f"node/{1000 + i}") for i in range(25)]
assign_identity(many, "Delhi")
en.mark_initial_status(many, True)
got = {}
w = en.EnrichmentWorker(many, got.update, lookup=FakeLookup(delay=0.1), rate_limit_s=0, batch_interval_s=0)
w.start()
time.sleep(0.15)
alive_before = w.is_alive()
xlsx = os.path.join(tempfile.mkdtemp(), "during.xlsx")
err = None
try:
    ae.save_area_to_excel(list(many), xlsx)
except Exception as e:  # pragma: no cover
    err = e
alive_during = alive_before and w.is_alive()
w.join(15)
df = pd.read_excel(xlsx)
check("D5a: export works while lookups run and does not stop the worker",
      err is None and alive_during and w.summary["COMPLETE"] == 25, f"err={err}, summary={w.summary}")
check("D5b: exported rows show Enrichment Status PENDING for unfinished rows",
      set(df["Enrichment Status"]) == {"PENDING"}, str(set(df["Enrichment Status"])))
lic = " ".join(pd.read_excel(xlsx, sheet_name="Sources & Licence")["Details"].astype(str))
check("D5c: the export notes that lookups were still running", "background lookups were still running" in lic)

# ── Non-blocking search path ─────────────────────────────────────────────────
def no_network(*a, **k):
    raise AssertionError("network used")


ae.requests.get = no_network
try:
    gm_rows = [ae._normalize_gmaps_result({"name": "Test Apartments", "latitude": 28.6315, "longitude": 77.2167},
                                          "Delhi", "DL")]
    ae._enrich_gmaps_dicts(gm_rows, "DL", lambda m, l="info": None, offline_only=True)
    ok_offline = True
except AssertionError:
    ok_offline = False
finally:
    ae.requests.get = real_get
check("B5n: deferred Google path makes no network calls and still sets the boundary district",
      ok_offline and gm_rows[0]["district"] == "New Delhi", gm_rows[0].get("district"))

final = ae._finalize_area_results(copy.deepcopy(gm_rows), "Delhi", lambda m, l="info": None,
                                  state_code="DL", background_enrichment=True)
check("B5o: the final pass assigns Unique ID, Display Name and PENDING status",
      final[0]["unique_id"].startswith("GEO-") and final[0]["display_name"] == "Test Apartments"
      and final[0]["enrichment_status"] == "PENDING", str({k: final[0].get(k) for k in ("unique_id", "enrichment_status")}))

check("P1: jarvis_maps.db, delhi data.xlsx and existing boundary files unchanged",
      all(_md5(p) == BEFORE[p] for p in PROTECTED))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
