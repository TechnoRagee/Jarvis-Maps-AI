"""
build_state_manifest.py
-----------------------
Writes boundaries/states/manifest.json describing the cached OpenStreetMap state outlines
(boundaries/states/<CODE>.json): source relation, verification flag, geometry, size, point
count and SHA-256 of each file, plus the ODbL licence and attribution.

It only records what can be read from the files themselves. These outlines were cached
without a download date, so the manifest gives each file's local modification time, labelled
as such - it is not a download date.

Usage:
  python tools/build_state_manifest.py           # write / refresh the manifest
  python tools/build_state_manifest.py --check   # verify the manifest still matches the files
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATES_DIR = os.path.join(ROOT, "boundaries", "states")
MANIFEST = os.path.join(STATES_DIR, "manifest.json")

LICENCE = {
    "name": "Open Database License (ODbL) 1.0",
    "url": "https://opendatacommons.org/licenses/odbl/1-0/",
    "attribution": "© OpenStreetMap contributors",
    "copyright_url": "https://www.openstreetmap.org/copyright",
}


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _points(geom: dict) -> int:
    def count(c):
        if c and isinstance(c[0], (int, float)):
            return 1
        return sum(count(x) for x in c)
    return count(geom.get("coordinates") or [])


def describe_files() -> dict:
    sys.path.insert(0, ROOT)
    from utils.area_explorer import INDIA_STATES_REGISTRY

    files = {}
    for name in sorted(os.listdir(STATES_DIR)):
        if not name.lower().endswith(".json") or name == "manifest.json":
            continue
        path = os.path.join(STATES_DIR, name)
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        code = os.path.splitext(name)[0].upper()
        geom = data.get("polygon_geom") or {}
        rel = data.get("relation_id")
        if rel is None:
            m = re.search(r"OSM_relation_(\d+)", str(data.get("source", "")))
            rel = int(m.group(1)) if m else None
        info = INDIA_STATES_REGISTRY.get(code, {})
        files[name] = {
            "state_code": code,
            "state_name": info.get("name", ""),
            "osm_relation": rel,
            "osm_relation_matches_registry": (rel == info.get("osm_relation")) if rel and info else None,
            "source_field": data.get("source", ""),
            "verified": bool(data.get("verified")),
            "geometry_type": geom.get("type", ""),
            "points": _points(geom),
            "bytes": os.path.getsize(path),
            "sha256": _sha256(path),
            "file_modified_at_local": _dt.datetime.fromtimestamp(os.path.getmtime(path)).isoformat(timespec="seconds"),
        }
    return files


def build() -> dict:
    return {
        "description": "Cached OpenStreetMap state outlines used for state-boundary checks.",
        "source": "OpenStreetMap relation outlines, fetched through Nominatim lookup "
                  "(utils.area_explorer.load_state_boundary) and cached locally",
        "licence": LICENCE,
        "download_date_note": ("These files were cached without a recorded download date. "
                               "'file_modified_at_local' is the local file timestamp, not a download date."),
        "generated_at_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "generator": "tools/build_state_manifest.py",
        "files": describe_files(),
    }


def check() -> int:
    if not os.path.exists(MANIFEST):
        print("manifest.json not found")
        return 1
    with open(MANIFEST, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    current = describe_files()
    problems = []
    for name, info in current.items():
        listed = manifest.get("files", {}).get(name)
        if not listed:
            problems.append(f"{name}: not in manifest")
        elif listed.get("sha256") != info["sha256"]:
            problems.append(f"{name}: checksum differs from manifest")
    for name in manifest.get("files", {}):
        if name not in current:
            problems.append(f"{name}: listed in manifest but file missing")
    for p in problems:
        print("  -", p)
    print("manifest matches files" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.check:
        sys.exit(check())
    m = build()
    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=2)
    print(f"Wrote {MANIFEST} ({len(m['files'])} file(s))")
