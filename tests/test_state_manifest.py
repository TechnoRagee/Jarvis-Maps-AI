"""
test_state_manifest.py
----------------------
boundaries/states/manifest.json must describe exactly the state outline files in the folder,
with matching checksums, OSM relations that agree with the state registry, and licence info.
Run: python tests/test_state_manifest.py
"""
import hashlib
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from utils.area_explorer import INDIA_STATES_REGISTRY  # noqa: E402

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


d = os.path.join(ROOT, "boundaries", "states")
m = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
on_disk = sorted(f for f in os.listdir(d) if f.endswith(".json") and f != "manifest.json")
check("M1: the manifest lists exactly the state files in the folder", sorted(m["files"]) == on_disk, str(on_disk))
bad = [f for f in on_disk
       if hashlib.sha256(open(os.path.join(d, f), "rb").read()).hexdigest() != m["files"][f]["sha256"]]
check("M2: every file's SHA-256 matches the manifest", not bad, str(bad))
check("M3: every OSM relation agrees with the state registry",
      all(v["osm_relation"] == INDIA_STATES_REGISTRY[v["state_code"]]["osm_relation"] for v in m["files"].values()))
check("M4: licence and attribution are recorded",
      m["licence"]["name"].startswith("Open Database License") and m["licence"]["attribution"] == "© OpenStreetMap contributors")
check("M5: the missing download date is stated, not invented",
      "not a download date" in m["download_date_note"] and all("downloaded_at" not in v for v in m["files"].values()))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
