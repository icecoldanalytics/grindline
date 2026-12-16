#!/usr/bin/env python3
"""
Generates data/dashboard.json with:
- Tonight's games + signal flags
- Last night's recap + signal results
- 2-day look-ahead
Runs daily via GitHub Actions (update-ticker.yml).

Makes no API call. Reads the files fetch_data.py saved:
  data/raw/games.json     - schedule, rest days, back-to-backs, last night's scores
  data/raw/odds_h2h.json  - tonight's moneylines, filtered to settings.BOOKMAKERS

Both files must be for today (site "today", MT) and fetched less than
MAX_AGE_HOURS ago. If either is missing, stale or for another date, the
previous dashboard.json is kept and the script exits 1.
"""

import os
from datetime import datetime, timedelta

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
import schedule_utils
from api_fetch import odds_h2h
from io_utils import atomic_write_json
from rest_edge import is_cancelled, is_rest_edge
from names import CITY_NAMES, TEAM_NAMES

DASHBOARD_PATH = settings.data_path("dashboard")
MAX_AGE_HOURS = settings.MAX_AGE_HOURS_DAILY
FINAL_STATES = ("OFF", "FINAL")

GAMES = {}        # games.json data, loaded once in main()


def _games_on(date_str):
    return schedule_utils.games_on(GAMES, date_str)


def _clock(start_time_utc, tz, label):
    """'6:30 PM MT' / '8:30 PM ET' (built from .hour: %-I isn't portable)."""
    dt = datetime.fromisoformat(start_time_utc.replace("Z", "+00:00")).astimezone(tz)
    return f"{dt.hour % 12 or 12}:{dt:%M %p} {label}"


def get_schedule(date_str):
    games = []
    for g in _games_on(date_str):
        # Finding #37: a postponed/cancelled game isn't really on this date.
        if g.get("schedule_state") in settings.POSTPONED_SCHEDULE_STATES:
            continue
        try:
            mt_time = _clock(g["start_time_utc"], settings.SITE_TZ, "MT")
            et_time = _clock(g["start_time_utc"], settings.NHL_TZ, "ET")
        except (AttributeError, TypeError, ValueError):
            mt_time = "TBD"
            et_time = "TBD"
        games.append({
            "away": g["away"],
            "home": g["home"],
            "time_mt": mt_time,
            "time_et": et_time,
            "game_id": g["game_id"],
        })
    return games


def get_scores(date_str):
    scores = []
    for g in _games_on(date_str):
        if g["state"] in FINAL_STATES:
            scores.append({
                "away": g["away"],
                "home": g["home"],
                "away_score": g["away_score"] if g["away_score"] is not None else 0,
                "home_score": g["home_score"] if g["home_score"] is not None else 0,
            })
    return scores


def get_teams_on_date(date_str):
    """Teams that played a regular-season game on date_str, for rest/B2B
    counting. Shared logic (regular-season + #37 postponed filter) lives in
    schedule_utils.teams_on_date."""
    return schedule_utils.teams_on_date(GAMES, date_str)


def get_best_odds(away, home, odds_data, game_date=None):
    # Shared with the ticker: odds_h2h.best_odds_for (best price per side across
    # books + the book, #34; wrong-date events skipped, #24). The dashboard
    # prices tonight AND a 2-day look-ahead, so game_date matters here.
    return odds_h2h.best_odds_for(away, home, odds_data, game_date=game_date)


def get_rest_days(team, played_1_ago, played_2_ago):
    if team in played_1_ago: return 1
    if team in played_2_ago: return 2
    return 3


def detect_signal(away, home, b2b_teams, played_1_ago, played_2_ago):
    away_b2b = away in b2b_teams
    home_b2b = home in b2b_teams
    away_rest = get_rest_days(away, played_1_ago, played_2_ago)
    home_rest = get_rest_days(home, played_1_ago, played_2_ago)

    if is_cancelled(away_rest, home_rest):
        return "cancel", away_b2b, home_b2b, home_rest
    if is_rest_edge(away_rest, home_rest):
        return "rest_edge", away_b2b, home_b2b, home_rest
    return "none", away_b2b, home_b2b, home_rest


def main():
    global GAMES
    now = raw_store.site_now()
    today = now.strftime("%Y-%m-%d")
    yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
    two_days_ago = (now - timedelta(days=2)).strftime("%Y-%m-%d")
    three_days_ago = (now - timedelta(days=3)).strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    day_after = (now + timedelta(days=2)).strftime("%Y-%m-%d")

    # %-d isn't portable (glibc-only) - built from .day directly instead.
    today_label = f"{now:%B} {now.day}, {now.year}"
    yesterday_dt = now - timedelta(days=1)
    yesterday_label = f"{yesterday_dt:%B} {yesterday_dt.day}"

    print(f"Generating dashboard.json for {today}")

    # Both inputs must be today's and fresh, or nothing is written.
    keep = f"Keeping the previous {DASHBOARD_PATH}."
    GAMES = raw_store.load_or_abort("games", today, keeping=keep)
    odds_data = odds_h2h.only_books(
        raw_store.load_or_abort("odds_h2h", today, keeping=keep), settings.BOOKMAKERS)

    # Schedules
    games_today = get_schedule(today)
    played_yesterday = get_teams_on_date(yesterday)
    played_two_days_ago = get_teams_on_date(two_days_ago)
    played_three_days_ago = get_teams_on_date(three_days_ago)

    # B2B = played yesterday AND playing today
    today_teams = set(g["away"] for g in games_today) | set(g["home"] for g in games_today)
    b2b_tonight = played_yesterday & today_teams

    # ── TONIGHT'S GAMES ──
    games_tonight = []
    for g in games_today:
        away, home = g["away"], g["home"]
        signal, away_b2b, home_b2b, home_rest = detect_signal(
            away, home, b2b_tonight, played_yesterday, played_two_days_ago
        )
        away_ml, home_ml, away_book, home_book = get_best_odds(
            away, home, odds_data, game_date=today)
        games_tonight.append({
            "away": away,
            "home": home,
            "away_city": CITY_NAMES.get(away, away),
            "away_name": TEAM_NAMES.get(away, away),
            "home_city": CITY_NAMES.get(home, home),
            "home_name": TEAM_NAMES.get(home, home),
            "time_et": g["time_et"],
            "time_mt": g["time_mt"],
            "signal": signal,
            "away_b2b": away_b2b,
            "home_b2b": home_b2b,
            "home_rest": home_rest,
            "away_ml": away_ml,
            "home_ml": home_ml,
            # Finding #34: the book offering each best price (None if unpriced).
            "away_ml_book": away_book,
            "home_ml_book": home_book,
        })

    # Sort: rest_edge first, then cancel, then none
    order = {"rest_edge": 0, "cancel": 1, "none": 2}
    games_tonight.sort(key=lambda x: order.get(x["signal"], 2))

    # ── LAST NIGHT'S RECAP ──
    scores_yesterday = get_scores(yesterday)
    # For last night's signal check: b2b = played two_days_ago AND played yesterday
    yesterday_teams = get_teams_on_date(yesterday)
    b2b_yesterday = played_two_days_ago & yesterday_teams

    last_night = []
    for s in scores_yesterday:
        away, home = s["away"], s["home"]
        signal, away_b2b, home_b2b, home_rest = detect_signal(
            away, home, b2b_yesterday, played_two_days_ago, played_three_days_ago
        )
        home_won = s["home_score"] > s["away_score"]
        fade_won = home_won  # we always fade the away team

        result = "none"
        note = "No signal · Neither team on B2B"
        if signal == "rest_edge":
            result = "hit" if fade_won else "miss"
            note = f"{away} on B2B away · {home} rested 2 days — Rest Edge, back {home}"
        elif signal == "cancel":
            result = "cancel"
            note = "Both teams on B2B — signal cancelled"

        last_night.append({
            "away": away,
            "home": home,
            "away_score": s["away_score"],
            "home_score": s["home_score"],
            "signal": signal,
            "result": result,
            "note": note,
            "fade_won": fade_won
        })

    # ── 2-DAY LOOK-AHEAD ──
    lookahead = []
    for date_str in [tomorrow, day_after]:
        _d = datetime.strptime(date_str, "%Y-%m-%d")
        date_label = f"{_d:%A, %B} {_d.day}"
        games = get_schedule(date_str)
        # Teams on B2B for that day = played the day before
        day_before = (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
        played_day_before = get_teams_on_date(day_before)
        played_two_before = get_teams_on_date(
            (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=2)).strftime("%Y-%m-%d")
        )
        date_teams = set(g["away"] for g in games) | set(g["home"] for g in games)
        b2b_that_day = played_day_before & date_teams

        for g in games:
            away, home = g["away"], g["home"]
            signal, away_b2b, home_b2b, home_rest = detect_signal(
                away, home, b2b_that_day, played_day_before, played_two_before
            )
            if signal in ("rest_edge", "cancel"):
                lookahead.append({
                    "date": date_str,
                    "date_label": date_label,
                    "away": away,
                    "home": home,
                    "signal": signal,
                    "away_b2b": away_b2b,
                    "home_b2b": home_b2b,
                    "home_rest": home_rest,
                    "time_et": g["time_et"]
                })

    # ── SUMMARY STATS ──
    n_rest_edge = sum(1 for g in games_tonight if g["signal"] == "rest_edge")

    output = {
        "date": today,
        "date_label": today_label,
        "yesterday_label": yesterday_label,
        "n_games": len(games_tonight),
        "n_rest_edge": n_rest_edge,
        "games_tonight": games_tonight,
        "last_night": last_night,
        "lookahead": lookahead
    }

    # Finding #65: one shared atomic writer (temp + single rename, rolling
    # .bak), so a mid-write kill can't truncate dashboard.json - the most-read
    # file on the site - and the last good copy is always on disk.
    os.makedirs(settings.DATA_DIR, exist_ok=True)
    atomic_write_json(DASHBOARD_PATH, output)

    print(f"✓ dashboard.json written — {len(games_tonight)} games, {n_rest_edge} Rest Edge signals")


if __name__ == "__main__":
    main()
