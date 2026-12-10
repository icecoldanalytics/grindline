#!/usr/bin/env python3
"""
Builds data/schedule_analysis.json: a full regular-season schedule
analysis (the season in settings.SEASON) for every current NHL team -
back-to-back counts, games per
calendar week, and each team's heaviest/lightest week, plus a league-wide
weekly view. Serves two audiences: season-long players use games-per-week
for streaming and start/sit decisions; DFS players use back-to-back counts
and weekly slate size for nightly lineup building.

Data source: data/raw/games.json (fetch_data.py builds it from the NHL's
club-schedule-season endpoint, the same 32 calls this script used to make
itself) - no API call here. Must be for today and less than MAX_AGE_HOURS
old, otherwise nothing is written and the script exits 1. Filtered to
game_type == 2 (regular season only - this also drops preseason's
split-squad exhibition games, which would otherwise double-count some
dates). games.json is checked when it is fetched: every team has all
settings.REGULAR_SEASON_GAMES (84) regular-season games, so the old
per-team "fetch failed, reuse the previous entry" fallback is gone and
stale_teams is always [].

Back-to-back: a team played the calendar day immediately before this game
- the same definition rest_edge.py and update_dashboard.py use elsewhere
in this repo.

Week: standard Monday-Sunday calendar weeks, keyed by that week's Monday
date. Not anchored to the season's own start date, since real fantasy
platforms almost universally use calendar weeks for matchup periods.

League-wide weekly totals are DISTINCT games (each game counted once, not
once per participating team) - deduplicated by the NHL's own game id,
since a plain sum of each team's weekly count would double every game.

Run:  python .github/scripts/prod/build_schedule_analysis.py
Writes data/schedule_analysis.json. Safe to rerun anytime - the NHL
schedule is static once published except for rare in-season reschedules,
which a rerun picks up automatically.
"""
import json
import os
import sys
from datetime import datetime, timedelta

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
from io_utils import atomic_write_json, sanity_check_or_abort
from names import FULL_NAMES   # the current 32 teams (was a copy of the same dict)

# Windows' console defaults to cp1252, which can't encode the checkmark
# used in the summary print below; GitHub Actions' ubuntu runners default
# to UTF-8 already, so this only matters for local runs.
SEASON_LABEL = settings.SEASON_LABEL
SEASON_START = settings.SEASON_START
SEASON_END = settings.SEASON_END
OUTPUT_PATH = settings.data_path("schedule_analysis")
MAX_AGE_HOURS = settings.MAX_AGE_HOURS_DAILY


def load_previous_output():
    """The last written schedule_analysis.json, the baseline for
    sanity_check_or_abort. None if absent or unreadable."""
    if not os.path.exists(OUTPUT_PATH):
        return None
    try:
        with open(OUTPUT_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"  could not read previous {OUTPUT_PATH} for comparison: {e}")
        return None


def _team_games_count(obj):
    """Sum of each team's own "games" count - a full season schedule has no
    legitimate reason to shrink between runs (reschedules move games, they
    don't remove them). Summing per-team counts the same way on both the
    previous file ({"teams": {...}}) and the in-memory {"teams": teams_out}
    passed at write time, rather than the league-wide distinct-game total."""
    return sum(t.get("games", 0) for t in obj.get("teams", {}).values())


def team_schedule(team, games):
    """This team's regular-season games, in date order, with the two fields
    analyze_team() and the league-wide dedup read (id, gameDate - the
    NHL's own game date, as the club-schedule-season endpoint gave it)."""
    out = [{"id": g["game_id"], "gameDate": g["date"]} for g in games.values()
           if g["game_type"] == settings.REGULAR_SEASON and team in (g["away"], g["home"])]
    out.sort(key=lambda g: g["gameDate"])
    return out


def week_start(date_str):
    """Monday of the calendar week containing date_str, as YYYY-MM-DD."""
    d = datetime.strptime(date_str, "%Y-%m-%d").date()
    monday = d - timedelta(days=d.weekday())
    return monday.strftime("%Y-%m-%d")


def analyze_team(team, games):
    dates = [g["gameDate"] for g in games]
    date_set = set(dates)

    b2b_dates = []
    for d in dates:
        prev = (datetime.strptime(d, "%Y-%m-%d").date() - timedelta(days=1)).strftime("%Y-%m-%d")
        if prev in date_set:
            b2b_dates.append(d)

    weekly = {}
    for d in dates:
        wk = week_start(d)
        weekly[wk] = weekly.get(wk, 0) + 1
    weekly_list = [{"week_start": wk, "games": n} for wk, n in sorted(weekly.items())]

    # weekly_list is only empty if a team has no regular-season games at
    # all (never true for a real NHL team); the placeholder just keeps
    # max/min from raising on an empty list.
    empty_week = {"week_start": None, "games": 0}
    heaviest = max(weekly_list, key=lambda w: w["games"]) if weekly_list else empty_week
    lightest = min(weekly_list, key=lambda w: w["games"]) if weekly_list else empty_week

    return {
        "team": team,
        "full_name": FULL_NAMES.get(team, team),
        "games": len(games),
        "back_to_backs": len(b2b_dates),
        "back_to_back_dates": b2b_dates,
        "weekly_games": weekly_list,
        "heaviest_week": heaviest,
        "lightest_week": lightest,
    }


def main():
    print(f"Building schedule analysis for {SEASON_LABEL}...")
    now = raw_store.site_now()
    all_games = raw_store.load_or_abort(                # before anything is written
        "games", now.strftime("%Y-%m-%d"),
        keeping=f"Keeping the previous {OUTPUT_PATH}.")
    previous_output = load_previous_output()

    teams_out = {}
    all_games_by_id = {}  # dedup for the league-wide weekly view

    for team in sorted(FULL_NAMES):
        games = team_schedule(team, all_games)
        for g in games:
            all_games_by_id[g["id"]] = g["gameDate"]
        analysis = analyze_team(team, games)
        teams_out[team] = analysis
        print(f"  {team}: {analysis['games']} games, {analysis['back_to_backs']} B2Bs "
              f"(heaviest week {analysis['heaviest_week']['games']}g on {analysis['heaviest_week']['week_start']}, "
              f"lightest week {analysis['lightest_week']['games']}g on {analysis['lightest_week']['week_start']})")

    league_weekly = {}
    for date_str in all_games_by_id.values():
        wk = week_start(date_str)
        league_weekly[wk] = league_weekly.get(wk, 0) + 1
    league_weekly_list = [{"week_start": wk, "games": n} for wk, n in sorted(league_weekly.items())]
    b2b_counts = {t: a["back_to_backs"] for t, a in teams_out.items()}

    # Finding #55: run the guards BEFORE the max()/min() below. Those raise
    # ValueError on an empty sequence, so thin/empty data used to crash with an
    # unhelpful traceback before any safety check ran. Guard first, then the
    # summary stats only run on data known to be present.
    sanity_check_or_abort(
        previous_output,
        {"teams": teams_out},
        count=_team_games_count,
        noun="total team-games",
    )
    if not league_weekly_list or not b2b_counts:
        # sanity_check_or_abort returns early on a first run (no previous) or an
        # all-zero previous, so it can't catch a genuinely empty slate here.
        # Abort cleanly (keep the previous file) rather than crash at max().
        print("\nABORTING: no games to analyze (empty schedule) - keeping the "
              f"previous {OUTPUT_PATH}.")
        sys.exit(1)

    heaviest_league_week = max(league_weekly_list, key=lambda w: w["games"])
    lightest_league_week = min(league_weekly_list, key=lambda w: w["games"])
    most_b2b_team = max(b2b_counts, key=b2b_counts.get)
    fewest_b2b_team = min(b2b_counts, key=b2b_counts.get)

    output = {
        "season": SEASON_LABEL,
        "generated": now.strftime("%Y-%m-%d %H:%M"),     # MT (was the runner's clock, UTC on GitHub)
        "season_start": SEASON_START,
        "season_end": SEASON_END,
        "total_games": len(all_games_by_id),
        "stale_teams": [],     # kept for the page; games.json has every team or the fetch fails
        "teams": teams_out,
        "league_weekly": league_weekly_list,
        "summary": {
            "heaviest_league_week": heaviest_league_week,
            "lightest_league_week": lightest_league_week,
            "most_back_to_backs": {"team": most_b2b_team, "count": b2b_counts[most_b2b_team]},
            "fewest_back_to_backs": {"team": fewest_b2b_team, "count": b2b_counts[fewest_b2b_team]},
            "avg_back_to_backs": round(sum(b2b_counts.values()) / len(b2b_counts), 1),
        },
    }

    os.makedirs(settings.DATA_DIR, exist_ok=True)
    atomic_write_json(OUTPUT_PATH, output)

    print(f"\n{'='*60}")
    print(f"Total distinct games: {len(all_games_by_id)}")
    print(f"Most B2Bs:   {most_b2b_team} ({b2b_counts[most_b2b_team]})")
    print(f"Fewest B2Bs: {fewest_b2b_team} ({b2b_counts[fewest_b2b_team]})")
    print(f"Heaviest league week: {heaviest_league_week['week_start']} ({heaviest_league_week['games']} games)")
    print(f"Lightest league week: {lightest_league_week['week_start']} ({lightest_league_week['games']} games)")
    print(f"\n✓ Wrote {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
