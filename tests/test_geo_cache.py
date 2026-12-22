"""
test_geo_cache.py
-----------------
Phase 2 (B3) tests: the separate geocoding cache. Uses a temporary cache file and checks
that jarvis_maps.db is never touched.
Run: python tests/test_geo_cache.py
"""
import hashlib
import os
import sqlite3
import sys
import tempfile
import threading

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

TMP = tempfile.mkdtemp()
os.environ["JARVIS_GEO_CACHE_FILE"] = os.path.join(TMP, "geo_cache_test.db")

MAIN_DB = os.path.join(ROOT, "jarvis_maps.db")


def _md5(path):
    if not os.path.exists(path):
        return None
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


MAIN_BEFORE = _md5(MAIN_DB)

from utils import geo_cache  # noqa: E402
import utils.area_explorer as ae  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


# ── Location and isolation ───────────────────────────────────────────────────
check("C1: cache file is the separate geo_cache file, not jarvis_maps.db",
      geo_cache.cache_path() == os.environ["JARVIS_GEO_CACHE_FILE"]
      and os.path.basename(geo_cache.cache_path()).lower() != "jarvis_maps.db")
os.environ.pop("JARVIS_GEO_CACHE_FILE")
default_path = geo_cache.cache_path()
os.environ["JARVIS_GEO_CACHE_FILE"] = os.path.join(TMP, "geo_cache_test.db")
check("C2: default location is cache/geo_cache.db in development",
      default_path.replace("\\", "/").endswith("cache/geo_cache.db"), default_path)

# ── Read / write / grouping / expiry ─────────────────────────────────────────
check("C3: empty cache returns None", geo_cache.get_reverse(28.6139, 77.2090) is None)
raw = {"address": {"suburb": "Connaught Place", "postcode": "110001", "state_district": "New Delhi"}}
check("C4: put succeeds", geo_cache.put_reverse(28.6139, 77.2090, raw) is True)
check("C5: raw response is returned unchanged", geo_cache.get_reverse(28.6139, 77.2090) == raw)
check("C6: a point in the same ~110 m cell reuses the entry", geo_cache.get_reverse(28.61401, 77.20896) == raw)
check("C7: a point in another cell does not", geo_cache.get_reverse(28.6200, 77.2090) is None)
check("C8: expired entries are not returned", geo_cache.get_reverse(28.6139, 77.2090, max_age_days=0) is None)
check("C9: different zoom is a separate entry", geo_cache.get_reverse(28.6139, 77.2090, zoom=18) is None)

# ── Thread safety ────────────────────────────────────────────────────────────
errors = []


def worker(n):
    try:
        for i in range(40):
            lat, lon = 28.50 + n * 0.01 + i * 0.001, 77.10
            geo_cache.put_reverse(lat, lon, {"n": n, "i": i})
            if geo_cache.get_reverse(lat, lon) != {"n": n, "i": i}:
                errors.append((n, i))
        geo_cache.close_thread_connections()
    except Exception as e:  # pragma: no cover
        errors.append(repr(e))


threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
[t.start() for t in threads]
[t.join() for t in threads]
check("C10: 8 threads writing and reading concurrently - no errors", not errors, str(errors[:3]))

# ── Integration with the reverse lookup ──────────────────────────────────────
calls = {"n": 0}


class FakeResp:
    def __init__(self, code, payload):
        self.status_code, self._p = code, payload

    def json(self):
        return self._p


real_get = ae.requests.get
ae._REVERSE_CACHE.clear()
ae.requests.get = lambda *a, **k: (calls.__setitem__("n", calls["n"] + 1),
                                   FakeResp(200, {"address": {"suburb": "Saket", "postcode": "110017",
                                                              "state_district": "South Delhi"}}))[1]
r1, net1 = ae._reverse_lookup(28.5245, 77.2066)
ae._REVERSE_CACHE.clear()                       # simulate an app restart
r2, net2 = ae._reverse_lookup(28.5245, 77.2066)
check("C11: first lookup uses the network and stores the response", net1 and calls["n"] == 1 and r1["suburb"] == "Saket")
check("C12: after a restart the same point is served from geo_cache.db (no network)",
      not net2 and calls["n"] == 1 and r2 == r1)

ae._REVERSE_CACHE.clear()
ae.requests.get = lambda *a, **k: (calls.__setitem__("n", calls["n"] + 1), FakeResp(503, {}))[1]
f1, _ = ae._reverse_lookup(28.7000, 77.1000)
f2, _ = ae._reverse_lookup(28.7000, 77.1000)
check("C13: failed requests are not cached (retried next time)", f1 == {} and f2 == {} and calls["n"] == 3,
      f"network calls={calls['n']}")
ae.requests.get = real_get

# ── Isolation from the main database ─────────────────────────────────────────
conn = sqlite3.connect(os.environ["JARVIS_GEO_CACHE_FILE"])
tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
conn.close()
check("C14: cache database holds only its own tables", tables == {"reverse_geocode", "cache_meta"}, str(tables))
geo_cache.close_thread_connections()
check("C15: jarvis_maps.db unchanged", _md5(MAIN_DB) == MAIN_BEFORE)

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
