"""
area_enrichment.py
------------------
Background lookups for Area Explorer results (Phase 3, B4 + B5).

Results are shown as soon as the search and the offline steps finish. This worker then fills
Parent Area, District, Tehsil and PIN for rows that still lack them, using reverse
geocoding: geo_cache.db first, Nominatim at most once per second otherwise.

Design
- B4: rows in the same ~330 m grid cell share one lookup (and one cache entry).
- Only a missing Parent Area or District queues a row. A missing PIN alone queues it only
  when PIN lookups are switched on (opt-in). A PIN in a response fetched anyway is still
  filled, since that costs no extra request. At most MAX_NETWORK_CALLS (500) online lookups
  per run; the rest are SKIPPED_LIMIT and resumable.
- The worker never touches the records. It reads a snapshot taken when it is created and
  sends updates (Unique ID -> fields) through a callback. The UI thread applies them with
  apply_updates(), which only fills blank fields and never replaces boundary districts or
  HIGH-confidence parents. Exports can therefore run at any time without interfering.
- Stop: the worker finishes the cell it is on, marks the rest STOPPED and exits. Completed
  rows keep their values; everything fetched is already in geo_cache.db, so "resume"
  (a new worker over STOPPED / FAILED / PENDING rows) only pays for what is left.
- Nothing is invented: a field is filled only when the provider returned it, and every
  filled value carries its source.

Enrichment Status values (per record)
  PENDING         queued for a background lookup
  COMPLETE        nothing was missing, or the lookup finished (fields stay blank if the
                  provider had no value)
  STOPPED         not looked up because Stop was pressed (resume to continue)
  FAILED          the lookup failed (network / rate limit); resume retries it
  SKIPPED_LIMIT   not looked up because the per-run network limit was reached
  NOT_RUN         background lookups were not requested for this result set
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

PENDING, COMPLETE, STOPPED, FAILED, SKIPPED_LIMIT, NOT_RUN = (
    "PENDING", "COMPLETE", "STOPPED", "FAILED", "SKIPPED_LIMIT", "NOT_RUN")
RETRYABLE = {PENDING, STOPPED, FAILED, SKIPPED_LIMIT}
GROUP_STEP_DEG = 0.003            # ~330 m grid cells (B4)
MAX_NETWORK_CALLS = 500           # per worker run; the rest becomes SKIPPED_LIMIT (resumable)
RATE_LIMIT_S = 1.05               # Nominatim usage policy: max 1 request per second
FILL_FIELDS = ("parent_area", "district", "tehsil", "postal_code")


def _blank(v: Any) -> bool:
    return v is None or str(v).strip() == "" or str(v).strip().lower() == "nan"


def _coords(rec: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    try:
        lat, lon = float(rec.get("latitude") or 0), float(rec.get("longitude") or 0)
    except (TypeError, ValueError):
        return None
    return (lat, lon) if lat and lon else None


def needs_lookup(rec: Dict[str, Any], include_pin: bool = False) -> bool:
    """
    A row needs a lookup when it has coordinates and lacks Parent Area or District.
    A missing PIN alone triggers a lookup only when PIN lookups are switched on
    (opt-in, because almost no source supplies PINs and that would query nearly every row).
    """
    if _coords(rec) is None:
        return False
    fields = ("parent_area", "district", "postal_code") if include_pin else ("parent_area", "district")
    return any(_blank(rec.get(f)) for f in fields)


def mark_initial_status(records: List[Dict[str, Any]], background: bool, include_pin: bool = False) -> int:
    """Sets enrichment_status after the search. Returns how many rows are PENDING."""
    pending = 0
    for r in records:
        if needs_lookup(r, include_pin):
            r["enrichment_status"] = PENDING if background else NOT_RUN
            pending += background
        else:
            r["enrichment_status"] = COMPLETE
    return pending


def _queued(rec: Dict[str, Any], include_pin: bool) -> bool:
    """Whether a row should be looked up now (retryable status, or PIN newly switched on)."""
    if not rec.get("unique_id") or not needs_lookup(rec, include_pin):
        return False
    status = rec.get("enrichment_status")
    if status in RETRYABLE:
        return True
    # Rows already finished for Parent Area / District that only lack a PIN become eligible
    # once PIN lookups are switched on - unless they were already looked up once.
    return (include_pin and status in (COMPLETE, NOT_RUN) and not rec.get("lookup_attempted")
            and _blank(rec.get("postal_code")))


def pending_count(records: List[Dict[str, Any]], include_pin: bool = False) -> int:
    return sum(1 for r in records if _queued(r, include_pin))


def plan_jobs(records: List[Dict[str, Any]], step: float = GROUP_STEP_DEG,
              include_pin: bool = False) -> List[Dict[str, Any]]:
    """Groups rows that should be looked up now into one job per grid cell (snapshot, read-only)."""
    from utils.geo_cache import cell_key
    jobs: Dict[str, Dict[str, Any]] = {}
    for r in records:
        if not _queued(r, include_pin):
            continue
        lat, lon = _coords(r)
        key = cell_key(lat, lon, step=step)
        job = jobs.setdefault(key, {"cell": key, "lat": lat, "lon": lon, "rows": []})
        job["rows"].append({
            "uid": r["unique_id"],
            "name": str(r.get("name") or ""),
            "missing": [f for f in FILL_FIELDS if _blank(r.get(f))],
        })
    return list(jobs.values())


def default_lookup(lat: float, lon: float, step: float = GROUP_STEP_DEG) -> Tuple[Optional[Dict[str, str]], bool, bool]:
    """
    Reverse geocode for a cell. Returns (fields, used_network, ok).
    geo_cache.db (separate file) first; Nominatim otherwise. Failures are not cached.
    """
    from utils import geo_cache
    from utils.area_explorer import NOMINATIM_REVERSE_URL, HEADERS, _parse_nominatim_address
    import requests

    cached = geo_cache.get_reverse(lat, lon, provider="nominatim", zoom=14, step=step)
    if cached is not None:
        return _parse_nominatim_address(cached), False, True
    try:
        resp = requests.get(NOMINATIM_REVERSE_URL,
                            params={"lat": lat, "lon": lon, "format": "json", "addressdetails": 1, "zoom": 14},
                            headers=HEADERS, timeout=15)
    except Exception:
        return None, True, False
    if resp.status_code != 200:
        return None, True, False
    try:
        payload = resp.json()
    except ValueError:
        return None, True, False
    geo_cache.put_reverse(lat, lon, payload, provider="nominatim", zoom=14, step=step)
    return _parse_nominatim_address(payload), True, True


def _row_update(row: Dict[str, Any], fields: Dict[str, str]) -> Dict[str, Any]:
    """Update for one row from a lookup result: only the fields the row was missing."""
    fill: Dict[str, Tuple[str, Dict[str, str]]] = {}
    shared = "shared ~330 m cell"
    if "parent_area" in row["missing"]:
        sub = (fields.get("suburb") or "").strip()
        nm = row["name"].strip().lower()
        if sub and sub.lower() not in nm and nm not in sub.lower():
            fill["parent_area"] = (sub, {"parent_source": f"Nominatim reverse geocode (suburb, {shared})",
                                         "parent_confidence": "LOW"})
    if "district" in row["missing"] and fields.get("district"):
        fill["district"] = (fields["district"], {"district_source": f"Nominatim reverse geocode ({shared})"})
    if "tehsil" in row["missing"] and fields.get("tehsil"):
        fill["tehsil"] = (fields["tehsil"], {})
    if "postal_code" in row["missing"] and fields.get("postcode"):
        fill["postal_code"] = (fields["postcode"], {})
    return {"enrichment_status": COMPLETE, "lookup_attempted": True, "fill": fill}


def apply_updates(records: List[Dict[str, Any]], updates: Dict[str, Dict[str, Any]]) -> List[str]:
    """
    Applies worker updates to the records (call on the UI thread). A field is filled only if
    it is still blank, so boundary districts, HIGH parents and anything set meanwhile are
    never overwritten. Returns the Unique IDs whose records changed.
    """
    by_uid = {r.get("unique_id"): r for r in records if r.get("unique_id")}
    changed: List[str] = []
    for uid, upd in updates.items():
        rec = by_uid.get(uid)
        if rec is None:
            continue
        touched = False
        status = upd.get("enrichment_status")
        if status and rec.get("enrichment_status") != status:
            rec["enrichment_status"] = status
            touched = True
        if upd.get("lookup_attempted") and not rec.get("lookup_attempted"):
            rec["lookup_attempted"] = True
        for field, (value, extra) in (upd.get("fill") or {}).items():
            if field in FILL_FIELDS and _blank(rec.get(field)) and not _blank(value):
                rec[field] = value
                for k, v in extra.items():
                    rec[k] = v
                touched = True
        if touched:
            changed.append(uid)
    return changed


class EnrichmentWorker(threading.Thread):
    """Background lookups over a snapshot of the records (see module docstring)."""

    def __init__(self, records: List[Dict[str, Any]],
                 on_updates: Callable[[Dict[str, Dict[str, Any]]], None],
                 on_progress: Optional[Callable[[int, int], None]] = None,
                 on_done: Optional[Callable[[Dict[str, Any]], None]] = None,
                 lookup: Callable[..., Tuple[Optional[Dict[str, str]], bool, bool]] = default_lookup,
                 max_network_calls: int = MAX_NETWORK_CALLS,
                 rate_limit_s: float = RATE_LIMIT_S,
                 batch_interval_s: float = 0.5,
                 step: float = GROUP_STEP_DEG,
                 failure_backoff_s: float = 10.0,
                 include_pin: bool = False):
        super().__init__(daemon=True, name="AreaEnrichmentWorker")
        self.include_pin = include_pin
        self.jobs = plan_jobs(records, step, include_pin)   # snapshot taken on the caller's thread
        self.total_rows = sum(len(j["rows"]) for j in self.jobs)
        self.on_updates, self.on_progress, self.on_done = on_updates, on_progress, on_done
        self.lookup, self.step = lookup, step
        self.max_network_calls, self.rate_limit_s = max_network_calls, rate_limit_s
        self.batch_interval_s = batch_interval_s
        self.failure_backoff_s = failure_backoff_s
        self._stop_event = threading.Event()
        self.summary: Dict[str, Any] = {}

    def stop(self) -> None:
        self._stop_event.set()

    @property
    def stopping(self) -> bool:
        return self._stop_event.is_set()

    def _wait(self, seconds: float) -> None:
        self._stop_event.wait(seconds)

    def run(self) -> None:
        counts = {COMPLETE: 0, STOPPED: 0, FAILED: 0, SKIPPED_LIMIT: 0}
        network_calls = cache_hits = 0
        batch: Dict[str, Dict[str, Any]] = {}
        last_flush = time.monotonic()
        done_rows = 0

        def flush(force: bool = False) -> None:
            nonlocal batch, last_flush
            if batch and (force or time.monotonic() - last_flush >= self.batch_interval_s):
                try:
                    self.on_updates(batch)
                except Exception:
                    pass
                batch = {}
                last_flush = time.monotonic()

        try:
            for j_idx, job in enumerate(self.jobs):
                if self.stopping:
                    for later in self.jobs[j_idx:]:
                        for row in later["rows"]:
                            batch[row["uid"]] = {"enrichment_status": STOPPED}
                            counts[STOPPED] += 1
                    break
                if network_calls >= self.max_network_calls:
                    for later in self.jobs[j_idx:]:
                        for row in later["rows"]:
                            batch[row["uid"]] = {"enrichment_status": SKIPPED_LIMIT}
                            counts[SKIPPED_LIMIT] += 1
                    break
                try:
                    fields, used_network, ok = self.lookup(job["lat"], job["lon"], step=self.step)
                except Exception:
                    fields, used_network, ok = None, True, False
                if used_network:
                    network_calls += 1
                else:
                    cache_hits += 1
                for row in job["rows"]:
                    if ok and fields is not None:
                        batch[row["uid"]] = _row_update(row, fields)
                        counts[COMPLETE] += 1
                    else:
                        batch[row["uid"]] = {"enrichment_status": FAILED}
                        counts[FAILED] += 1
                done_rows += len(job["rows"])
                if self.on_progress:
                    try:
                        self.on_progress(done_rows, self.total_rows)
                    except Exception:
                        pass
                flush()
                if used_network:
                    # Respect the provider's rate limit; back off harder after a failure
                    self._wait(self.rate_limit_s if ok else max(self.rate_limit_s, self.failure_backoff_s))
        finally:
            flush(force=True)
            try:
                from utils import geo_cache
                geo_cache.close_thread_connections()
            except Exception:
                pass
            self.summary = {"rows": self.total_rows, "cells": len(self.jobs), "network_calls": network_calls,
                            "cache_hits": cache_hits, "stopped": self.stopping, **counts}
            if self.on_done:
                try:
                    self.on_done(self.summary)
                except Exception:
                    pass
