"""
Saved API responses in data/raw/, so each source is fetched once per run
(by fetch_data.py) and every other script reads the saved file.

Every raw file has the same envelope:
  {
    "name":       "odds_h2h",
    "service":    "odds_api",
    "endpoint":   "https://api.the-odds-api.com/v4/sports/icehockey_nhl/odds/",
    "params":     {...},            what was asked for (never API keys)
    "for_date":   "2026-11-18",     the date the data is about, when it has one
    "fetched_at": "2026-11-18T11:55:03+00:00",
    "meta":       {...}             extras the module returned (e.g. ESPN's own timestamp)
    "data":       ...               the parsed answer, as the api_fetch module returns it
  }

A failed fetch never overwrites a good file; it is recorded in
data/raw/manifest.json instead, so readers and alerts can see what failed.

Readers call load(name, max_age_hours=..., for_date=...). A missing, stale or
wrong-date file raises RawDataError, so a job stops instead of silently using
yesterday's data.
"""
from __future__ import annotations

import dataclasses
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import settings

RAW_DIR = os.path.join(settings.DATA_DIR, "raw")
MANIFEST_PATH = os.path.join(RAW_DIR, "manifest.json")
ERROR_LOG_PATH = os.path.join(RAW_DIR, "error_log.json")
ERROR_LOG_KEEP = 500          # newest entries kept


class RawDataError(Exception):
    """A raw file is missing, stale, for the wrong date, or unreadable."""


def _path(name: str) -> str:
    return os.path.join(RAW_DIR, f"{name}.json")


def _jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, set):
        return sorted(_jsonable(v) for v in value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return value


def _write_json(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)          # never leaves a half-written file


def _read_manifest() -> dict:
    try:
        with open(MANIFEST_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def log_error(dataset: str, reason: str, failures: Optional[list] = None,
              mark_failed: bool = True) -> dict:
    """Append one error for `dataset` to data/raw/error_log.json (newest
    last). `failures` are FetchResults (or plain dicts) with the details:
    endpoint, status code, the service's reply. Never contains API keys:
    endpoints are stored without query strings.

    mark_failed=True also marks the dataset failed in the manifest. Use
    False for partial errors in a dataset that was still saved."""
    entry = {
        "dataset": dataset,
        "logged_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "partial": not mark_failed,
        "reason": reason,
        "failures": [f.error_record() if hasattr(f, "error_record") else f
                     for f in (failures or [])],
    }
    try:
        with open(ERROR_LOG_PATH, encoding="utf-8") as f:
            log = json.load(f)
    except (FileNotFoundError, ValueError):
        log = []
    log = (log + [entry])[-ERROR_LOG_KEEP:]
    _write_json(ERROR_LOG_PATH, log)
    if not mark_failed:
        return entry

    manifest = _read_manifest()
    previous = manifest.get(dataset, {})
    manifest[dataset] = {
        "ok": False,
        "attempted_at": entry["logged_at"],
        "error": reason,
        "fetched_at": previous.get("fetched_at"),     # last good copy, still on disk
        "for_date": previous.get("for_date"),
    }
    _write_json(MANIFEST_PATH, manifest)
    return entry


def save(name: str, result, *, params: Optional[dict] = None,
         for_date: Optional[str] = None, meta: Optional[dict] = None) -> bool:
    """Save a successful FetchResult as data/raw/<name>.json and record the
    outcome in the manifest. Returns True if the file was written. A failed
    result writes nothing and is added to the error log."""
    if not result.ok:
        log_error(name, result.error or "fetch failed", [result])
        return False
    manifest = _read_manifest()
    entry = {
        "service": result.service,
        "endpoint": result.endpoint,
        "for_date": for_date,
        "attempted_at": result.fetched_at,
        "ok": result.ok,
    }
    if result.ok:
        envelope = {
            "name": name,
            "service": result.service,
            "endpoint": result.endpoint,
            "params": params or {},
            "for_date": for_date,
            "fetched_at": result.fetched_at,
            "meta": _jsonable(meta if meta is not None else result.meta),
            "data": _jsonable(result.data),
        }
        _write_json(_path(name), envelope)
        entry["fetched_at"] = result.fetched_at
        entry["items"] = len(result.data) if isinstance(result.data, (list, dict, set)) else None
    else:
        entry["error"] = result.error
        entry["error_body"] = (result.error_body or "")[:500] or None
        previous = manifest.get(name, {})
        entry["fetched_at"] = previous.get("fetched_at")   # last good copy, still on disk
    manifest[name] = entry
    _write_json(MANIFEST_PATH, manifest)
    return result.ok


def load(name: str, *, max_age_hours: Optional[float] = None,
         for_date: Optional[str] = None) -> dict:
    """Return the envelope of data/raw/<name>.json (use ["data"]).

    Raises RawDataError when the file is missing, older than max_age_hours,
    or about a different date than for_date."""
    path = _path(name)
    try:
        with open(path, encoding="utf-8") as f:
            envelope = json.load(f)
    except FileNotFoundError:
        raise RawDataError(f"{path} not found - did fetch_data.py run?")
    except ValueError as e:
        raise RawDataError(f"{path} is not valid JSON ({e})")

    if for_date is not None and envelope.get("for_date") != for_date:
        raise RawDataError(f"{path} is for {envelope.get('for_date')}, expected {for_date}")

    if max_age_hours is not None:
        fetched = datetime.fromisoformat(envelope["fetched_at"])
        age = datetime.now(timezone.utc) - fetched
        if age > timedelta(hours=max_age_hours):
            raise RawDataError(f"{path} is {age.total_seconds() / 3600:.1f}h old "
                               f"(limit {max_age_hours}h, fetched {envelope['fetched_at']})")
    return envelope


def load_or_abort(name: str, for_date: Optional[str] = None, *,
                  max_age_hours: Optional[float] = settings.MAX_AGE_HOURS_DAILY,
                  keeping: Optional[str] = None,
                  return_envelope: bool = False):
    """load(), but turn a RawDataError into a clean abort instead of a traceback.

    Every prod reader wrapped `load()` in the same way: on RawDataError print
    "ABORTING: <why>" and exit non-zero (so the previous output file is kept),
    otherwise log "<name>: fetched <when> (for <date>)" and return the data.
    This is that one copy; pass the per-script bits as arguments.

      for_date        the site "today" the file must be about (None = don't check)
      max_age_hours   freshness limit (default MAX_AGE_HOURS_DAILY; live-score
                      readers pass MAX_AGE_MINUTES_LIVE/60, etc.)
      keeping         a short clause naming what is left untouched on abort,
                      e.g. "Keeping the previous dashboard.json." or "Nothing
                      logged (signal_log.json kept)." Appended to the message.
      return_envelope True to get the whole envelope (callers that need
                      fetched_at/meta); default returns just envelope["data"].

    Aborts with SystemExit(1) via a message, which prints the message to stderr
    and exits non-zero - the same effect the old sys.exit(1)/raise SystemExit
    wrappers had."""
    try:
        raw = load(name, for_date=for_date, max_age_hours=max_age_hours)
    except RawDataError as e:
        tail = f" {keeping}" if keeping else ""
        raise SystemExit(f"ABORTING: {e}.{tail}")
    print(f"  {name}: fetched {raw['fetched_at']} (for {raw['for_date']})")
    return raw if return_envelope else raw["data"]


def site_now() -> datetime:
    """The current moment in site time (MT) - for scripts that need the full
    datetime (a timestamp label, .date(), a yesterday offset), not just the
    "%Y-%m-%d" string site_today() returns.

    GRINDLINE_TODAY ("YYYY-MM-DD") overrides the DATE for local testing (e.g.
    to capture a slate that hasn't started yet), keeping the real MT time of
    day so timestamps still look normal. Never set it in CI."""
    now = datetime.now(settings.SITE_TZ)
    override = os.environ.get("GRINDLINE_TODAY", "").strip()
    if override:
        d = datetime.strptime(override, "%Y-%m-%d").date()
        now = now.replace(year=d.year, month=d.month, day=d.day)
    return now


def site_today() -> str:
    """The site's "today" (MT), the date every daily raw file is fetched for."""
    return site_now().strftime("%Y-%m-%d")
