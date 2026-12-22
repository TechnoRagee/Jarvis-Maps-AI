"""
pin_provenance.py
-----------------
Source provenance and GODL-India attribution for exports (Phase 4, Stage 4).

pin_source_rows(areas) returns "Item / Details" rows describing every All India PIN Code
Directory run that the exported records actually used (for PIN validation or a Search By
Pincode area), with the attribution and notices the Government Open Data License - India
asks for: provider, source, licence and the dataset URL; no endorsement; no warranty; no
guarantee of continued updates. It also states how the PIN data was (not) used, and notes
when no directory was active or a fallback search was used.

Nothing here invents a source: rows are produced only from run metadata stored at import time.
"""

from __future__ import annotations

from typing import Any, Dict, List, Set

PROVIDER = "Department of Posts, Ministry of Communications, Government of India"
PLATFORM = "Open Government Data (OGD) Platform India (data.gov.in)"
LICENCE_NOTICE = ("Licensed under the Government Open Data License - India (GODL-India). The data "
                  "provider does not endorse this use; the data is provided without warranty, and the "
                  "provider does not guarantee continued supply of updated data.")
USAGE_NOTICE = ("How the PIN data is used: existing PINs are checked for existence only (never assigned "
                "or changed); post-office coordinates are points used to build a search area, not PIN "
                "delivery boundaries; postal district labels are not used as administrative districts.")


def attribution_text(run: Dict[str, Any]) -> str:
    """GODL-India attribution statement for one import run."""
    return (f"{run.get('source_name') or 'All India Pincode Directory'} — {PROVIDER}; published on {PLATFORM}; "
            f"{run.get('source_url', '')}. {LICENCE_NOTICE}")


def runs_used(areas: List[Dict[str, Any]]) -> Set[int]:
    ids: Set[int] = set()
    for a in areas:
        for key in ("pin_validation_run", "search_area_run"):
            v = a.get(key)
            if v not in (None, ""):
                try:
                    ids.add(int(v))
                except (TypeError, ValueError):
                    pass
    return ids


def pin_source_rows(areas: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    from utils.pin_directory import get_run

    rows: List[Dict[str, str]] = []
    ids = runs_used(areas)
    for run_id in sorted(ids):
        run = get_run(run_id)
        if not run:
            rows.append({"Item": f"All India PIN Directory (run {run_id})",
                         "Details": "Run metadata is not available on this computer."})
            continue
        rows.append({"Item": f"All India PIN Directory (run {run_id})", "Details": attribution_text(run)})
        rows.append({"Item": f"PIN Directory provenance (run {run_id})",
                     "Details": (f"Downloaded {run.get('downloaded_at', '')}; imported {run.get('imported_at', '')}; "
                                 f"file {run.get('file_name', '')}; SHA-256 {run.get('file_sha256', '')}; "
                                 f"{run.get('row_count', 0)} post-office rows; licence "
                                 f"{'verified' if run.get('licence_verified') else 'NOT verified'}"
                                 + (f" ({run.get('licence_reference')})" if run.get('licence_reference') else "")
                                 + f"; status {run.get('status', '')}.")})
        counts = (run.get("summary") or {}).get("coord_status_counts") or {}
        if counts:
            rows.append({"Item": f"PIN Directory coordinate checks (run {run_id})",
                         "Details": "; ".join(f"{k}: {v}" for k, v in sorted(counts.items()))
                                    + f". Rules: {run.get('rules', {})}"})
    if ids:
        rows.append({"Item": "PIN data usage", "Details": USAGE_NOTICE})

    statuses = {a.get("pin_validation") for a in areas}
    if "NO_DIRECTORY" in statuses:
        rows.append({"Item": "PIN Validation",
                     "Details": "No official PIN directory was active, so the existence of PINs was not checked "
                                "(rows marked NO_DIRECTORY)."})
    methods = {a.get("search_area_method") for a in areas if a.get("search_area_method")}
    if "nominatim_postalcode_fallback" in methods:
        rows.append({"Item": "PIN search area",
                     "Details": "The search area came from the Nominatim postal-code search (OpenStreetMap data, "
                                "ODbL) because no usable official post-office point was available. It is not a "
                                "PIN boundary."})
    return rows
