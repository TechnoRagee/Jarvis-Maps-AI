"""
pin_validation.py
-----------------
PIN existence validation for Area Explorer results (Phase 4, Stage 2).

Each record's existing postal_code is checked against the ACTIVE official All India PIN
Code Directory (utils.pin_directory). The result is a flag only:

  VALID             the PIN exists in the official directory
  NOT_IN_DIRECTORY  a well-formed 6-digit PIN that the directory does not list
  MALFORMED         the record's PIN is not a 6-digit Indian PIN
  NO_PIN            the record has no PIN (nothing is filled in)
  NO_DIRECTORY      no official directory is active, so existence is unknown

Rules (Phase 4 decisions)
- The record's postal_code is never changed, filled or "corrected".
- No PIN is ever assigned from the nearest post office.
- Every result is auditable: it records which directory run decided it (run ID, download
  date, file SHA-256) and when the check ran.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Iterable, List, Optional

VALID, NOT_IN_DIRECTORY, MALFORMED, NO_PIN, NO_DIRECTORY = (
    "VALID", "NOT_IN_DIRECTORY", "MALFORMED", "NO_PIN", "NO_DIRECTORY")


def _blank(v: Any) -> bool:
    return v is None or str(v).strip() == "" or str(v).strip().lower() in ("nan", "none")


def directory_label(active: Optional[Dict[str, Any]]) -> str:
    """Human-readable provenance of the directory run used for a check."""
    if not active:
        return ""
    return (f"All India Pincode Directory, run {active['run_id']} "
            f"(downloaded {active.get('downloaded_at', '')}, sha256 {str(active.get('file_sha256', ''))[:12]})")


def validate_records(records: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """
    Sets pin_validation, pin_validation_source, pin_validation_run and pin_validated_at on each
    record (in place). Returns counts per result. Never modifies postal_code.
    """
    from utils.pin_directory import active_pin_set, normalize_pin

    try:
        active, pins = active_pin_set()
    except Exception:          # the separate store is unavailable: report "unknown", never "invalid"
        active, pins = None, frozenset()
    label = directory_label(active)
    run_id = active["run_id"] if active else None
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    counts: Dict[str, int] = {}

    for r in records:
        raw = r.get("postal_code")
        if _blank(raw):
            result = NO_PIN
        elif active is None:
            result = NO_DIRECTORY
        else:
            pin = normalize_pin(raw)
            if not pin:
                result = MALFORMED
            elif pin in pins:
                result = VALID
            else:
                result = NOT_IN_DIRECTORY
        r["pin_validation"] = result
        r["pin_validation_source"] = label if result in (VALID, NOT_IN_DIRECTORY, MALFORMED) else ""
        r["pin_validation_run"] = run_id if result in (VALID, NOT_IN_DIRECTORY, MALFORMED) else None
        r["pin_validated_at"] = now
        counts[result] = counts.get(result, 0) + 1
    return counts


def validate_changed(records: List[Dict[str, Any]], unique_ids: Iterable[str]) -> Dict[str, int]:
    """Re-validates only the records whose Unique IDs changed (e.g. after background lookups)."""
    wanted = set(unique_ids)
    return validate_records(r for r in records if r.get("unique_id") in wanted)
