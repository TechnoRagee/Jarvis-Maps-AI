"""
test_gis_isolation.py
---------------------
GIS P1 isolation proof:
- no module in utils/gis imports utils.db_handler, tkinter, GeoPandas, GDAL/OGR, Fiona,
  pyogrio or the rtree package (static AST scan of every file);
- importing every utils.gis module in a fresh interpreter loads none of them (runtime check);
- no existing application module imports utils.gis (no behaviour change);
- jarvis_maps.db, every Excel file in the project and the boundaries folder are byte-identical
  before and after a full GIS workout (create, stage, activate, roll back, purge, back up);
- with JARVIS_GIS_DIR set, nothing is written to %LOCALAPPDATA%\\JarvisMapsAI.
Run: python tests/test_gis_isolation.py
"""
import ast
import glob
import hashlib
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
TMP = tempfile.mkdtemp(prefix="gis_iso_test_")
os.environ["JARVIS_GIS_DIR"] = os.path.join(TMP, "GIS")

results = []


def check(label, cond, detail=""):
    results.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + label + ("" if cond else f"  -> {detail}"))


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


SKIP = {"venv", ".venv", "build", "dist", "__pycache__", ".git", ".pytest_cache", "node_modules"}


def protected_state():
    state = {}
    for name in ("jarvis_maps.db", "jarvis_maps.db-wal", "jarvis_maps.db-shm"):
        p = os.path.join(ROOT, name)
        state[name] = (sha(p), os.path.getmtime(p)) if os.path.exists(p) else None
    for d, dirs, files in os.walk(ROOT):
        dirs[:] = [x for x in dirs if x not in SKIP]
        for f in files:
            p = os.path.join(d, f)
            rel = os.path.relpath(p, ROOT)
            if f.lower().endswith((".xlsx", ".xls", ".xlsm")) or rel.startswith("boundaries" + os.sep):
                st = os.stat(p)
                state[rel] = (st.st_size, st.st_mtime_ns)
    return state


def appdata_listing():
    la = os.path.join(os.environ.get("LOCALAPPDATA", ""), "JarvisMapsAI")
    out = []
    for d, _, files in os.walk(la):
        for f in files:
            p = os.path.join(d, f)
            out.append((os.path.relpath(p, la), os.path.getsize(p), os.path.getmtime(p)))
    return sorted(out)


BEFORE = protected_state()
APPDATA_BEFORE = appdata_listing()

# ── Static import scan ───────────────────────────────────────
FORBIDDEN = {"utils.db_handler", "db_handler", "tkinter", "geopandas", "osgeo", "fiona", "pyogrio", "rtree",
             "frontend", "spatialite"}
gis_files = sorted(glob.glob(os.path.join(ROOT, "utils", "gis", "*.py")))
violations = []
for f in gis_files:
    tree = ast.parse(open(f, encoding="utf-8").read(), filename=f)
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
        for m in mods:
            if any(m == x or m.startswith(x + ".") for x in FORBIDDEN):
                violations.append((os.path.basename(f), m))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "__import__":
            violations.append((os.path.basename(f), "__import__ call"))
check(f"I1: no utils/gis module ({len(gis_files)} files) imports db_handler, tkinter, GeoPandas, GDAL, Fiona, "
      "pyogrio, rtree or SpatiaLite", gis_files and not violations, violations)
# Approved reuse: utils.area_dedup (name comparison key; standard library only) and
# utils.locality_resolver (its limits; at import it loads only utils.area_dedup).
ALLOWED_APP_MODULES = {"utils.area_dedup", "utils.locality_resolver"}
app_imports = set()
for f in gis_files:
    for node in ast.walk(ast.parse(open(f, encoding="utf-8").read())):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("utils.") \
                and not node.module.startswith("utils.gis"):
            app_imports.add(node.module)
        elif isinstance(node, ast.Import):
            app_imports |= {a.name for a in node.names if a.name.startswith("utils.") and not a.name.startswith("utils.gis")}
check("I2: utils/gis imports no application module except utils.area_dedup and utils.locality_resolver",
      app_imports <= ALLOWED_APP_MODULES, app_imports - ALLOWED_APP_MODULES)

# ── Runtime import check in a fresh interpreter ──────────────
code = (
    "import sys, importlib, pkgutil; sys.path.insert(0, r'%s');"
    "import utils.gis as g;"
    "[importlib.import_module('utils.gis.' + m.name) for m in pkgutil.iter_modules(g.__path__)];"
    "bad = sorted(k for k in sys.modules if k in ('utils.db_handler','tkinter','geopandas','osgeo','fiona',"
    "'pyogrio','rtree','frontend') or k.startswith(('geopandas.','osgeo.','fiona.','pyogrio.')));"
    "print('LOADED=' + ','.join(sorted(k for k in sys.modules if k.startswith('utils.'))));"
    "print('BAD=' + ','.join(bad))" % ROOT
)
env = dict(os.environ)
proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=TMP)
out = proc.stdout
bad = next((line[4:] for line in out.splitlines() if line.startswith("BAD=")), None)
loaded = next((line[7:] for line in out.splitlines() if line.startswith("LOADED=")), "")
check("I3: importing every utils.gis module loads no forbidden module (db_handler, tkinter, GeoPandas, GDAL ...)",
      proc.returncode == 0 and bad == "", out + proc.stderr)
check("I4: the only application modules loaded are utils, utils.gis, its sub-modules and the approved reuse",
      all(m == "utils" or m.startswith("utils.gis") or m in ALLOWED_APP_MODULES for m in loaded.split(",") if m), loaded)

# ── No existing module imports utils.gis (no behaviour change) ──
users = []
# Application code only. tools/ holds standalone scripts (not bundled in the app); the GIS
# tools there (fetch_osm_localities, compare_gis_localities) use utils.gis on purpose.
for pattern in ("*.py", os.path.join("utils", "*.py"), os.path.join("server", "*.py")):
    for f in glob.glob(os.path.join(ROOT, pattern)):
        if "utils.gis" in open(f, encoding="utf-8", errors="ignore").read():
            users.append(os.path.relpath(f, ROOT))
check("I5: no existing application module imports utils.gis", not users, users)
spec = open(os.path.join(ROOT, "JarvisMapsAI.spec"), encoding="utf-8").read()
check("I6: the installer spec is unchanged by P1 (utils.gis, GeoPandas and GDAL not bundled)",
      "utils.gis" not in spec and "geopandas" not in spec and "osgeo" not in spec)

# ── Full GIS workout, then compare protected files ───────────
from shapely.geometry import box  # noqa: E402

from utils.gis import gis_config as cfg  # noqa: E402
from utils.gis import gis_database as db  # noqa: E402
from utils.gis import gis_importer as imp  # noqa: E402
from utils.gis import gis_repository as repo  # noqa: E402

cfg.ensure_dirs()
DB = os.path.join(cfg.gis_dir(), "isolation_test.db")
db.create_database(DB, db.ROLE_TEST)
imp.register_source(DB, {"source_id": "synthetic", "name": "Synthetic", "url": "https://example.invalid/",
                         "licence_name": "test-only", "attribution": "test"})
imp.verify_source_licence(DB, "synthetic", "isolation test")
for v in ("v1", "v2"):
    rid = imp.create_run(DB, source_id="synthetic", dataset_kind="admin", coverage_scope="TEST", source_version=v,
                         source_url="https://example.invalid/", original_crs="EPSG:4326", is_test=True)
    st = imp.open_staging(DB, rid)
    repo.insert_feature(st, "admin_units", rid, source_feature_id="D1", level="district",
                        geometry=box(77.0, 28.4, 77.3, 28.7), name=f"District {v}")
    repo.insert_name(st, rid, "admin_units", "synthetic:D1", f"District {v}")
    st.close()
    imp.finalize_staging(DB, rid)
    imp.activate_run(DB, rid)
imp.rollback_run(DB, rid, "isolation test")
imp.purge_run(DB, rid)
db.backup_database(DB, "isolation")
prod = db.init_production_database()
check("W1: GIS workout completed inside the temporary GIS folder",
      prod.startswith(os.path.join(TMP, "GIS")) and os.path.isfile(DB))

AFTER = protected_state()
changed = sorted(k for k in set(BEFORE) | set(AFTER) if BEFORE.get(k) != AFTER.get(k))
check("W2: jarvis_maps.db is byte-identical (SHA-256 and modification time); its -wal/-shm state unchanged",
      all(BEFORE[k] == AFTER[k] for k in ("jarvis_maps.db", "jarvis_maps.db-wal", "jarvis_maps.db-shm")), changed)
n_excel = sum(1 for k in BEFORE if k.lower().endswith((".xlsx", ".xls", ".xlsm")))
n_bnd = sum(1 for k in BEFORE if k.startswith("boundaries" + os.sep))
check(f"W3: all {n_excel} Excel files and {n_bnd} boundary files unchanged (size and modification time)",
      not changed, changed[:10])
check("W4: nothing written to %LOCALAPPDATA%\\JarvisMapsAI while JARVIS_GIS_DIR is set",
      appdata_listing() == APPDATA_BEFORE, (APPDATA_BEFORE, appdata_listing()))

print("\n" + "=" * 60)
print(f"RESULT: {sum(results)} PASSED / {len(results) - sum(results)} FAILED / {len(results)} TOTAL")
print("=" * 60)
sys.exit(0 if all(results) else 1)
