"""
fetch_osm_localities.py
-----------------------
GIS P3 download tool: fetches a state's named OpenStreetMap localities through the Overpass
API and preserves the response, unchanged, in the GIS raw folder:

    <GIS>\\raw\\osm\\localities-<STATE>-<osm_base>\\
        response.json      the Overpass response exactly as received (read-only)
        query.overpassql   the query that was sent
        manifest.json      endpoint, download time, OSM data timestamp, SHA-256, counts,
                           licence (ODbL) and attribution

What is fetched (inside the state's OSM boundary relation, named features only):
    place = suburb | quarter | neighbourhood | city_block | village | hamlet | locality |
            isolated_dwelling | town                                  (nodes, ways, relations)
    landuse = residential | industrial                                 (ways, relations)
Not fetched: administrative wards (a separate decision: OSM ward delimitation is unconfirmed),
commercial / retail areas (points-of-interest layer, later stage).

Nothing is written to the project folder or to jarvis_maps.db. The GIS package itself never
uses the network; this tool is run on purpose, once per download.

Usage:  python tools/fetch_osm_localities.py DL
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import stat
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import requests  # noqa: E402

from utils.gis import gis_config as cfg  # noqa: E402

STATE_RELATIONS = {"DL": 1942586}
ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
PLACE_VALUES = "suburb|quarter|neighbourhood|city_block|village|hamlet|locality|isolated_dwelling|town"
LANDUSE_VALUES = "residential|industrial"
USER_AGENT = "JarvisMapsAI-GIS/1.0 (desktop GIS import tool)"


def build_query(relation_id: int, timeout: int = 300) -> str:
    area = 3600000000 + relation_id
    return (
        f"[out:json][timeout:{timeout}];\n"
        f"area(id:{area})->.st;\n"
        "(\n"
        f'  node["place"~"^({PLACE_VALUES})$"]["name"](area.st);\n'
        f'  way["place"~"^({PLACE_VALUES})$"]["name"](area.st);\n'
        f'  relation["place"~"^({PLACE_VALUES})$"]["name"](area.st);\n'
        f'  way["landuse"~"^({LANDUSE_VALUES})$"]["name"](area.st);\n'
        f'  relation["landuse"~"^({LANDUSE_VALUES})$"]["name"](area.st);\n'
        ");\n"
        "out geom;\n"
    )


def fetch(state: str) -> str:
    state = state.upper()
    if state not in STATE_RELATIONS:
        raise SystemExit(f"No OSM relation configured for {state}")
    query = build_query(STATE_RELATIONS[state])
    last_err = None
    for endpoint in ENDPOINTS:
        for attempt in range(3):
            try:
                resp = requests.post(endpoint, data={"data": query}, timeout=360,
                                     headers={"User-Agent": USER_AGENT})
                if resp.status_code == 200:
                    break
                last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            except requests.RequestException as exc:
                last_err = str(exc)
            time.sleep(10 * (attempt + 1))
        else:
            continue
        break
    else:
        raise SystemExit(f"Overpass download failed: {last_err}")

    body = resp.content
    data = json.loads(body)
    if data.get("remark"):
        raise SystemExit(f"Overpass reported a problem, nothing saved: {data['remark']}")
    elements = data.get("elements", [])
    if not elements:
        raise SystemExit("Overpass returned no elements, nothing saved")
    osm_base = data.get("osm3s", {}).get("timestamp_osm_base", "")
    stamp = osm_base.replace(":", "-") or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    cfg.ensure_dirs()
    folder = cfg.assert_writable(os.path.join(cfg.subdir("raw"), "osm", f"localities-{state}-{stamp}"))
    if os.path.exists(folder):
        raise SystemExit(f"Already downloaded: {folder}")
    os.makedirs(folder)

    resp_path = cfg.assert_writable(os.path.join(folder, "response.json"))
    with open(resp_path, "wb") as fh:
        fh.write(body)
    with open(cfg.assert_writable(os.path.join(folder, "query.overpassql")), "w", encoding="utf-8") as fh:
        fh.write(query)
    counts: dict = {}
    for e in elements:
        tags = e.get("tags", {})
        key = f"{e['type']}:" + (f"place={tags['place']}" if "place" in tags else f"landuse={tags.get('landuse')}")
        counts[key] = counts.get(key, 0) + 1
    manifest = {
        "state_code": state,
        "state_osm_relation": STATE_RELATIONS[state],
        "source": "OpenStreetMap, downloaded through the Overpass API",
        "endpoint": endpoint,
        "downloaded_at_utc": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "osm_base_timestamp": osm_base,
        "licence": {"name": "Open Database License (ODbL) 1.0",
                    "url": "https://opendatacommons.org/licenses/odbl/1-0/",
                    "attribution": "© OpenStreetMap contributors",
                    "copyright_url": "https://www.openstreetmap.org/copyright"},
        "files": {"response.json": {"sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body)}},
        "element_count": len(elements),
        "element_counts": dict(sorted(counts.items())),
        "not_fetched": {"wards": "administrative wards: OSM delimitation unconfirmed (separate decision)",
                        "commercial_retail": "commercial / retail areas: points-of-interest stage"},
        "generator": "tools/fetch_osm_localities.py",
    }
    with open(cfg.assert_writable(os.path.join(folder, "manifest.json")), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=1)
    os.chmod(resp_path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
    return folder


def main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("state", nargs="?", default="DL")
    args = ap.parse_args(argv)
    folder = fetch(args.state)
    print(folder)
    print(open(os.path.join(folder, "manifest.json"), encoding="utf-8").read())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
