#!/usr/bin/env python3
"""
Failure surfacing for the data pipeline. One script, three sub-commands:

  python monitor.py check-freshness
      Reads data/raw/manifest.json and exits 1 (loudly) if ANY dataset is
      not ok, or not for today. Run as the LAST step of Daily Build, after
      the commit - a second, independent net under the per-script input
      checks: even if a script's own staleness guard were bypassed or a new
      dataset were added without one, a stale/failed dataset still turns the
      run red here. Odds (odds_h2h, odds_props) are allowed to be stale/
      failed WITHOUT failing the build (they are non-strict by design), but
      are always reported.

  python monitor.py alert "<subject>" "<body>"
      Sends one Brevo email to settings.ALERT_TO. Used by the workflows on
      failure. No-op (prints, exit 0) if no recipient/key is configured, so
      a missing secret never masks the original failure.

  python monitor.py heartbeat
      Dead-man switch, run from a SEPARATE schedule (not the pipeline it
      watches). Fails + alerts if the newest fetch recorded in data/raw (the
      fetched_at inside each file, NOT the file's own time) is older than
      settings.HEARTBEAT_MAX_AGE_HOURS - i.e. the daily build did not run,
      or ran but wrote nothing. Catches total silence, which a red-run
      check never can (a run that never starts is never red).

Reads BREVO_API_KEY, GRINDLINE_ALERT_TO (comma-separated), GRINDLINE_ALERT_FROM.
"""
import json
import os
import sys
from datetime import datetime, timezone

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store
import settings
from api_fetch import brevo

# Datasets whose failure must NOT fail the build (non-strict by design).
NON_CRITICAL = {"odds_h2h", "odds_props", "live_scores"}


def send_alert(subject, body):
    """Brevo email to settings.ALERT_TO. Returns True if sent. Never raises -
    an alert path that crashed would hide the very failure it reports."""
    api_key = os.environ.get("BREVO_API_KEY", "")
    if not api_key or not settings.ALERT_TO:
        print(f"  [alert not sent: {'no BREVO_API_KEY' if not api_key else 'no GRINDLINE_ALERT_TO'}] "
              f"{subject}")
        return False
    try:
        result = brevo.send_email(
            api_key,
            sender_name=settings.ALERT_SENDER_NAME,
            sender_email=settings.ALERT_SENDER_EMAIL,
            subject=subject,
            html=f"<pre>{body}</pre>",
            text=body,
            to=settings.ALERT_TO,
        )
    except Exception as e:                       # noqa: BLE001 - alert must never crash the caller
        print(f"  [alert send raised {type(e).__name__}: {e}]")
        return False
    if result.ok:
        print(f"  alert emailed to {', '.join(settings.ALERT_TO)} (messageId {result.data})")
        return True
    print(f"  [alert send failed: {result.error}]")
    return False


def _manifest():
    with open(raw_store.MANIFEST_PATH, encoding="utf-8") as f:
        return json.load(f)


def check_freshness():
    """Exit 1 if any CRITICAL dataset is not ok or not for today."""
    today = raw_store.site_today()
    try:
        manifest = _manifest()
    except FileNotFoundError:
        print(f"::error::{raw_store.MANIFEST_PATH} not found - did fetch_data.py run at all?")
        return 1

    critical_bad, noncritical_bad = [], []
    for name, entry in sorted(manifest.items()):
        ok = entry.get("ok") is True
        fresh = entry.get("for_date") == today
        if ok and fresh:
            continue
        why = []
        if not ok:
            why.append("not ok")
        if not fresh:
            why.append(f"for_date={entry.get('for_date')} (expected {today})")
        line = f"{name}: {', '.join(why)}"
        (noncritical_bad if name in NON_CRITICAL else critical_bad).append(line)

    for line in noncritical_bad:
        print(f"::warning::stale/failed (non-critical): {line}")
    if critical_bad:
        for line in critical_bad:
            print(f"::error::stale/failed dataset: {line}")
        print(f"::error::check-freshness: {len(critical_bad)} critical dataset(s) not fresh for {today}")
        return 1
    print(f"check-freshness: all critical datasets ok and for {today}"
          + (f" ({len(noncritical_bad)} non-critical stale, see warnings)" if noncritical_bad else ""))
    return 0


def _fetched_at(path):
    """The fetch time stored INSIDE a data/raw envelope (UTC), or None for a
    file without one (manifest.json, error_log.json) or that can't be read.
    File mtimes can't be used: a fresh CI checkout stamps every file with the
    checkout time, so the newest mtime is always ~now and stale data would
    always look fresh."""
    try:
        with open(path, encoding="utf-8") as f:
            stamp = json.load(f).get("fetched_at")
        dt = datetime.fromisoformat(stamp) if stamp else None
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    if dt is not None and dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def heartbeat():
    """Alert + exit 1 if no dataset in data/raw was fetched within the max age."""
    now = datetime.now(timezone.utc)
    newest, newest_name = None, None
    if os.path.isdir(raw_store.RAW_DIR):
        for fn in os.listdir(raw_store.RAW_DIR):
            p = os.path.join(raw_store.RAW_DIR, fn)
            if not fn.endswith(".json") or not os.path.isfile(p):
                continue
            stamp = _fetched_at(p)
            if stamp is not None and (newest is None or stamp > newest):
                newest, newest_name = stamp, fn

    if newest is None:
        body = (f"Heartbeat: no dataset in {raw_store.RAW_DIR} has a fetch time - the folder is "
                f"missing, empty or unreadable (checked {now:%Y-%m-%d %H:%M UTC}).")
        print(f"::error::{body}")
        send_alert("Grindline: data pipeline — NO DATA", body)
        return 1

    age_h = (now - newest).total_seconds() / 3600
    if age_h > settings.HEARTBEAT_MAX_AGE_HOURS:
        body = (f"Heartbeat: the newest fetch in data/raw ({newest_name}, fetched "
                f"{newest:%Y-%m-%d %H:%M UTC}) is {age_h:.1f}h old "
                f"(limit {settings.HEARTBEAT_MAX_AGE_HOURS}h) as of {now:%Y-%m-%d %H:%M UTC}. "
                f"The daily build likely did not run, or ran without writing data. "
                f"Check cron-job.org and the latest Daily Build run.")
        print(f"::error::{body}")
        send_alert("Grindline: data pipeline — STALE / did not run", body)
        return 1
    print(f"heartbeat: ok - newest fetch ({newest_name}) is {age_h:.1f}h old "
          f"(limit {settings.HEARTBEAT_MAX_AGE_HOURS}h)")
    return 0


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: monitor.py {check-freshness | alert <subject> <body> | heartbeat}")
    cmd = sys.argv[1]
    if cmd == "check-freshness":
        return check_freshness()
    if cmd == "heartbeat":
        return heartbeat()
    if cmd == "alert":
        if len(sys.argv) < 4:
            raise SystemExit('usage: monitor.py alert "<subject>" "<body>"')
        send_alert(sys.argv[2], sys.argv[3])
        return 0        # alert itself never fails the caller
    raise SystemExit(f"unknown command: {cmd}")


if __name__ == "__main__":
    sys.exit(main())
