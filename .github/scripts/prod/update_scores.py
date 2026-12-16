#!/usr/bin/env python3
"""
Writes data/scores.json (live and final NHL scores) for the betting page.
Runs every 15 minutes during game hours via GitHub Actions (update-scores.yml).

Makes no API call. Reads data/raw/live_scores.json, which the same workflow
refreshes just before (python .github/scripts/prod/fetch_data.py live_scores).
The file must be for today (MT) and less than MAX_AGE_MINUTES old -
otherwise the previous scores.json is kept and the script exits 1.
"""

import os
import sys

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
from io_utils import atomic_write_json
from names import CITY_NAMES as CITY_MAP

SCORES_PATH = settings.data_path("scores")
MAX_AGE_MINUTES = settings.MAX_AGE_MINUTES_LIVE


def load_live_scores(today):
    try:
        raw = raw_store.load("live_scores", for_date=today, max_age_hours=MAX_AGE_MINUTES / 60)
    except raw_store.RawDataError as e:
        print(f"ABORTING: {e}. Keeping the previous {SCORES_PATH}.")
        sys.exit(1)
    print(f"live_scores: fetched {raw['fetched_at']} (for {raw['for_date']})")
    return raw["data"]


def main():
    now = raw_store.site_now()
    today = now.strftime("%Y-%m-%d")
    live_scores = load_live_scores(today)

    games = []
    for g in live_scores.values():          # NHL score API order
        state = g.get("state") or ""
        away = g["away"]
        home = g["home"]
        away_score = g["away_score"] if g.get("away_score") is not None else 0
        home_score = g["home_score"] if g.get("home_score") is not None else 0

        period = g.get("period") or 0
        period_type = g.get("period_type") or "REG"
        clock = g.get("clock") or ""

        if period_type == "OT":
            period_label = "OT"
        elif period_type == "SO":
            period_label = "SO"
        elif period == 1:
            period_label = "1st"
        elif period == 2:
            period_label = "2nd"
        elif period == 3:
            period_label = "3rd"
        else:
            period_label = ""

        if state in ("LIVE", "CRIT"):
            status = "live"
            display = f"{period_label} · {clock}" if clock else period_label
        elif state in ("OFF", "FINAL"):
            status = "final"
            display = "Final"
            if period_type == "OT":
                display = "Final/OT"
            elif period_type == "SO":
                display = "Final/SO"
        else:
            # PRE and any unrecognized/empty state both read as upcoming.
            status = "pre"
            display = "Upcoming"

        games.append({
            "away": away,
            "home": home,
            "away_city": CITY_MAP.get(away, away),
            "home_city": CITY_MAP.get(home, home),
            "away_score": away_score,
            "home_score": home_score,
            "status": status,
            "display": display,
            "period_label": period_label
        })

    output = {
        "date": today,
        "updated": now.strftime("%I:%M %p MT"),
        "games": games
    }

    # Finding #65: atomic write (temp + single rename, rolling .bak) like the
    # other page writers, so a kill mid-write can't truncate scores.json. (The
    # .bak is a local artifact; the workflow commits only scores.json + the
    # error log and drops the rest with `git checkout -- data/`.)
    os.makedirs(settings.DATA_DIR, exist_ok=True)
    atomic_write_json(SCORES_PATH, output)

    live = sum(1 for g in games if g["status"] == "live")
    final = sum(1 for g in games if g["status"] == "final")
    print(f"✓ scores.json written — {live} live, {final} final, {len(games)} total")


if __name__ == "__main__":
    main()
