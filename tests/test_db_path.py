"""
test_db_path.py
---------------
D7 tests: the Area Explorer harvest uses the same main database file as the rest of the app,
including in the installed (PyInstaller "frozen") app, where it must be
%LOCALAPPDATA%\\JarvisMapsAI\\jarvis_maps.db instead of the temporary code folder.

The installed app is simulated in separate Python processes (sys.frozen = True, LOCALAPPDATA
pointed at a temporary folder), so the real jarvis_maps.db is never opened for writing.
Run: python tests/test_db_path.py
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def _db_content(path, immutable=False):
    """Tables + row counts, read-only. immutable=True for the real jarvis_maps.db: SQLite then
    creates no -wal/-shm files next to it. Not used for databases this test writes (a WAL
    with un-checkpointed rows would be ignored)."""
    import pathlib
    mode = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    c = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + mode, uri=True)
    t = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    out = {x: c.execute(f"SELECT COUNT(*) FROM [{x}]").fetchone()[0] for x in t}
    c.close()
    return out


MAIN_DB = os.path.join(ROOT, "jarvis_maps.db")
MAIN_BEFORE = _db_content(MAIN_DB, immutable=True) if os.path.exists(MAIN_DB) else None

PASS, FAIL = "[PASS]", "[FAIL]"
results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(f"{PASS if cond else FAIL} | {label}" + (f" - {detail}" if detail else ""))


# Child process: optionally simulate the installed app, then report paths and run a tiny harvest
CHILD = r'''
import json, os, sys
mode = sys.argv[2]
sys.path.insert(0, sys.argv[1])
if mode in ("frozen", "frozen_env"):
    sys.frozen = True                                   # what PyInstaller sets in the installed app
import utils.db_handler as dbh
import utils.area_explorer as ae
out = {"db_handler": dbh.DB_FILE, "area_explorer": ae.DB_PATH, "resolved": ae.resolve_main_db_path()}
if sys.argv[3] == "harvest":
    class R:
        status_code = 200
        def json(self): return {"elements": [{"type": "node", "id": 1, "lat": 28.52, "lon": 77.21,
                                              "tags": {"place": "suburb", "name": "Saket"}}]}
    ae.fetch_overpass_with_backoff = lambda *a, **k: (R(), "")   # no network
    ae.enrich_parent_areas = lambda recs, **k: recs
    ae.load_state_boundary = lambda *a, **k: None
    recs, _ = ae.harvest_region_exhaustive("TestRegion", [28.50, 77.19, 28.54, 77.23], max_depth=1,
                                           log_callback=lambda m, l="info": None)
    out["harvested"] = [r.name for r in recs]
    out["checkpoints_seen_by_history_tab"] = dbh.count_checkpoints()
print(json.dumps(out))
'''

child_py = os.path.join(tempfile.mkdtemp(), "child.py")
with open(child_py, "w", encoding="utf-8") as f:
    f.write(CHILD)


def run_child(mode, action="paths", extra_env=None):
    env = {k: v for k, v in os.environ.items() if k != "JARVIS_DB_FILE"}
    env.update(extra_env or {})
    p = subprocess.run([sys.executable, child_py, ROOT, mode, action], capture_output=True, text=True,
                       env=env, timeout=180)
    if p.returncode != 0:
        raise RuntimeError(p.stderr[-2000:])
    return json.loads(p.stdout.strip().splitlines()[-1])


def norm(p):
    return os.path.normcase(os.path.abspath(p))


# ── Development (not frozen): unchanged location ─────────────────────────────
dev = run_child("dev")
check("D1: in development the harvest uses <project>/jarvis_maps.db (unchanged)",
      norm(dev["area_explorer"]) == norm(MAIN_DB) == norm(dev["db_handler"]), dev["area_explorer"])

# ── Installed app (simulated): LOCALAPPDATA, same file as the rest of the app ─
local = tempfile.mkdtemp()
frz = run_child("frozen", extra_env={"LOCALAPPDATA": local})
expected = os.path.join(local, "JarvisMapsAI", "jarvis_maps.db")
check("F1: in the installed app the harvest uses %LOCALAPPDATA%\\JarvisMapsAI\\jarvis_maps.db",
      norm(frz["area_explorer"]) == norm(expected), frz["area_explorer"])
check("F2: ...which is exactly the file the rest of the app uses (db_handler)",
      norm(frz["area_explorer"]) == norm(frz["db_handler"]) == norm(frz["resolved"]))
check("F3: it is no longer the code folder (PyInstaller's temporary folder in a real install)",
      norm(os.path.dirname(frz["area_explorer"])) != norm(ROOT))

# ── Override for tests / portable setups ─────────────────────────────────────
custom = os.path.join(tempfile.mkdtemp(), "custom.db")
env_run = run_child("frozen_env", extra_env={"LOCALAPPDATA": local, "JARVIS_DB_FILE": custom})
check("E1: JARVIS_DB_FILE overrides the location for both db_handler and the harvest",
      norm(env_run["area_explorer"]) == norm(custom) == norm(env_run["db_handler"]))

# ── A harvest in the simulated installed app writes to LOCALAPPDATA ──────────
local2 = tempfile.mkdtemp()
h = run_child("frozen", "harvest", extra_env={"LOCALAPPDATA": local2})
target = os.path.join(local2, "JarvisMapsAI", "jarvis_maps.db")
check("H1: the harvest ran and its database is in LOCALAPPDATA", h["harvested"] == ["Saket"] and os.path.exists(target))
content = _db_content(target)
check("H2: checkpoints and harvested areas are saved there (they persist after the app closes)",
      content.get("area_harvest_checkpoints", 0) >= 1 and content.get("area_explorer_results", 0) == 1, str(content))
check("H3: the History tab (db_handler) sees those checkpoints in the same file",
      h["checkpoints_seen_by_history_tab"] >= 1, str(h["checkpoints_seen_by_history_tab"]))
check("H4: the D2 guard still holds: no area_tile_records table is created", "area_tile_records" not in content)

check("P1: the real jarvis_maps.db content is unchanged",
      MAIN_BEFORE is None or _db_content(MAIN_DB, immutable=True) == MAIN_BEFORE)

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
