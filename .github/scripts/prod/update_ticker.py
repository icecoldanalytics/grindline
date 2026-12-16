#!/usr/bin/env python3
"""
Generates data/ticker.json with tonight's NHL games + moneyline odds.
Runs daily via GitHub Actions (update-ticker.yml), triggered by cron-job.org.

Makes no API call. Reads the files fetch_data.py saved:
  data/raw/games.json           - tonight's games (NHL game date = site "today")
  data/raw/odds_h2h.json        - moneylines, filtered to settings.BOOKMAKERS

Both files must be for today (site "today", MT) and fetched less than
MAX_AGE_HOURS ago. If either is missing, stale or for another date, the
previous ticker.json is kept and the script exits 1.
"""

import os
import sys
from datetime import datetime

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
from api_fetch import odds_h2h
from io_utils import atomic_write_json

TICKER_PATH = settings.data_path("ticker")
MAX_AGE_HOURS = settings.MAX_AGE_HOURS_DAILY


def _mt_clock(iso_utc, on_error):
    """A UTC ISO timestamp -> MT clock label like '6:00 PM MT', or `on_error`
    if it is missing/unparseable. Built from .hour so it works on Linux and
    Windows alike (the old %-I format was glibc-only)."""
    try:
        dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone(settings.SITE_TZ)
    except (AttributeError, ValueError):
        return on_error
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'} MT"


def format_mt(start_time_utc):
    """A game's start time (UTC ISO) -> '6:00 PM MT', or 'TBD' if absent."""
    return _mt_clock(start_time_utc, on_error="TBD")


def load_schedule(today):
    try:
        raw = raw_store.load("games", for_date=today, max_age_hours=MAX_AGE_HOURS)
    except raw_store.RawDataError as e:
        print(f"Schedule error: {e}")
        return None
    # Tonight = games on the NHL's own game date, every game type (preseason
    # shows in September), ordered by start time like the old schedule call.
    tonight = sorted((g for g in raw["data"].values() if g["date"] == today),
                     key=lambda g: (g["start_time_utc"] or "", g["game_id"]))
    games = [
        {
            "away": g["away"],
            "home": g["home"],
            "time": format_mt(g["start_time_utc"]),
        }
        for g in tonight
    ]
    print(f"Found {len(games)} games today (schedule fetched {raw['fetched_at']})")
    return games


def load_odds(today):
    try:
        raw = raw_store.load("odds_h2h", for_date=today, max_age_hours=MAX_AGE_HOURS)
    except raw_store.RawDataError as e:
        print(f"Odds error: {e}")
        return None, None
    print(f"Odds fetched {raw['fetched_at']}")
    # Finding #61: return the odds fetch time too, so the ticker can show when
    # the prices were taken instead of implying they are live all day.
    return odds_h2h.only_books(raw["data"], settings.BOOKMAKERS), raw["fetched_at"]


def odds_as_of_label(fetched_at):
    """odds_h2h.json's fetched_at (UTC ISO) -> MT clock label like '6:02 AM MT'
    (the moment the prices were actually pulled). '' if unparseable."""
    return _mt_clock(fetched_at, on_error="")


def get_best_odds(away_abbr, home_abbr, odds_data, game_date=None):
    # Shared with the dashboard: odds_h2h.best_odds_for (best price per side
    # across books + the book, #34; wrong-date events skipped, #24).
    return odds_h2h.best_odds_for(away_abbr, home_abbr, odds_data, game_date=game_date)


def main():
    today = raw_store.site_today()
    games = load_schedule(today)
    if games is None:
        print(f"ABORTING: keeping the previous {TICKER_PATH}.")
        sys.exit(1)
    odds_data, odds_fetched_at = load_odds(today)
    if odds_data is None:
        print(f"ABORTING: keeping the previous {TICKER_PATH}.")
        sys.exit(1)

    output_games = []
    for g in games:
        away_ml, home_ml, away_book, home_book = get_best_odds(
            g["away"], g["home"], odds_data, game_date=today)
        output_games.append({
            "away": g["away"],
            "home": g["home"],
            "time": g["time"],
            "away_ml": away_ml,
            "home_ml": home_ml,
            # Finding #34: the book that offered the best price, so "best" is
            # verifiable. None when no book priced that side.
            "away_ml_book": away_book,
            "home_ml_book": home_book,
        })

    output = {
        "date": today,
        # Finding #61: when the moneylines were actually pulled. The ticker
        # shows one morning snapshot all day, so the site can label the prices
        # "as of 6:02 AM MT" rather than implying they are live.
        "odds_as_of": odds_fetched_at,                      # UTC ISO, machine-readable
        "odds_as_of_label": odds_as_of_label(odds_fetched_at),  # 'H:MM AM/PM MT' for display
        "games": output_games
    }

    # Finding #39: atomic write (temp + rename) with a rolling .bak, matching
    # the dashboard/season-board writers - a mid-write kill can't truncate
    # ticker.json, and the last good copy is preserved alongside it. (Failed/
    # stale inputs already exit 1 above, so a bad fetch never reaches here.)
    os.makedirs(settings.DATA_DIR, exist_ok=True)
    atomic_write_json(TICKER_PATH, output)

    print(f"✓ ticker.json written with {len(output_games)} games")


if __name__ == "__main__":
    main()
