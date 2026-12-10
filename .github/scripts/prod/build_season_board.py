#!/usr/bin/env python3
"""
Builds data/season_board.json: a season-long fantasy roster board - the
schedule-density and workload context that drives streaming and
start/sit decisions, not a nightly DFS board. Every number comes from the
files fetch_data.py saved (see below) or data/schedule_analysis.json -
nothing is estimated, projected, or invented.

This replaced an earlier DFS-framed version (implied game totals, implied
team goals, stacking) - dropped entirely, not just de-emphasized, because
Alberta has no legal single-game DFS: that market-implied-total data
served a use case this audience doesn't have. What's left, and what this
script leads with, is squarely season-long: how many games a team plays
THIS calendar week (the core streaming decision - a 4-game week is worth
starting into, a 2-game week is a bye to plan around), rest days and
back-to-backs, which goalie last started for each team (a fact, not a
prediction - see the note below), and usage leaders by ice time and
shot rate.

Games-this-week comes straight from data/schedule_analysis.json
(build_schedule_analysis.py's weekly_games per team, Monday-Sunday
calendar weeks) - this script does not recompute it, just joins tonight's
teams against that already-published season-long view, and separately
surfaces a league-wide "who plays how much this week" ranking, since
that comparison across all 32 teams - not just tonight's - is the real
streaming signal.

Goalie last-start: the NHL API has no pregame starter-confirmation
endpoint (checked the gamecenter landing/matchup widget - it only has
season-level stat comparisons, not tonight's lineup), so this reports
the real factual thing that does exist instead of guessing: which
goalie started that team's most recent completed regular-season game,
and the date. Never labeled "confirmed" or "projected."

Rest days: the same day-by-day "who played on which date" lookback
update_dashboard.py and capture_signals.py use, restricted to
regular-season games (gameType == 2) only - matching exactly what
backtest_rest_signals.py's published record (509 games, 62.1%, +5.6%
ROI) validated, since its Odds-API-sourced data never contained a
preseason game to begin with.

Goalie SV%/GAA and skater usage leaders are joined against each team's
actual current roster (data/raw/rosters.json) - players since traded or
waived off a team never show for it (confirmed concretely before: Darnell
Nurse, no longer on Edmonton, was showing up as a "current" Edmonton usage
leader). Every stat is tagged current vs. last_season and the page must
show that label.

Makes no API call. Reads what fetch_data.py saved:
  data/raw/games.json     - tonight's slate, rest days, each team's last
                            starting goalie, and every finished game's
                            boxscore (the source of the stats below)
  data/raw/rosters.json   - current rosters
  data/raw/player_stats.json - only before the first regular-season game,
                            for last season's numbers
Each must be for today and less than MAX_AGE_HOURS old, otherwise nothing
is written and the script exits 1.

Stats are "with this team", as club-stats/{team}/now gave them before: a
skater's games, average TOI and shots, and a goalie's SV% and GAA, summed
from this season's regular-season boxscores for this team only - a player
traded mid-season shows only his games for his current team. Before the
season's first regular-season game, last season's league totals are shown
(labelled last_season); club-stats gave last season's numbers for this
team, so a player traded during last season can differ there.

Run:  python .github/scripts/prod/build_season_board.py [YYYY-MM-DD]
Defaults to today. An explicit date lets this be tested against a real
past or future slate without inventing data. Writes data/season_board.json.
Requires data/schedule_analysis.json to already exist (build it first
with build_schedule_analysis.py).
"""
import json
import os
import sys
from datetime import datetime, timedelta

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
import schedule_utils
from io_utils import atomic_write_json
from names import FULL_NAMES   # the current 32 teams (was a copy of the same dict)

# Finding #38: one shared rest-day lookback for every counter (was 12 here,
# 10/20 in capture_signals) so the season board's rest/B2B display can't
# diverge from the live signal after a long break.
LOOKBACK_DAYS = settings.REST_LOOKBACK_DAYS
MAX_AGE_HOURS = settings.MAX_AGE_HOURS_DAILY
FINAL_STATES = ("OFF", "FINAL")
SCHEDULE_ANALYSIS_PATH = settings.data_path("schedule_analysis")
OUTPUT_PATH = settings.data_path("season_board")
GAMES = {}        # games.json data, loaded once in main()


def week_start_of(date_obj):
    monday = date_obj - timedelta(days=date_obj.weekday())
    return monday.strftime("%Y-%m-%d")


def load_schedule_analysis():
    if not os.path.exists(SCHEDULE_ANALYSIS_PATH):
        raise SystemExit(
            f"{SCHEDULE_ANALYSIS_PATH} not found. Run build_schedule_analysis.py first - "
            f"this script joins against it rather than recomputing weekly game counts."
        )
    with open(SCHEDULE_ANALYSIS_PATH, encoding="utf-8") as f:
        return json.load(f)


def games_this_week(team, schedule_analysis, week_key):
    team_info = schedule_analysis.get("teams", {}).get(team)
    if not team_info:
        return None
    wk = next((w for w in team_info["weekly_games"] if w["week_start"] == week_key), None)
    return wk["games"] if wk else 0


# ── Schedule / rest (same day-by-day lookback as the live signal) ───────
def _games_on(date_str):
    return schedule_utils.games_on(GAMES, date_str)


def get_schedule(date_str):
    """Every game on the NHL's own game date, all game types, as the old
    schedule/{date} call listed them."""
    return [{"away": g["away"], "home": g["home"], "startTimeUTC": g["start_time_utc"] or ""}
            for g in _games_on(date_str)]


def get_teams_on_date(date_str):
    """Teams that played a regular-season game on date_str, for rest/B2B
    counting. Shared logic (regular-season + #37 postponed filter) lives in
    schedule_utils.teams_on_date - the same definition update_dashboard.py and
    capture_signals.py use."""
    return schedule_utils.teams_on_date(GAMES, date_str)


def rest_days_for(team, today, teams_by_date):
    for back in range(1, LOOKBACK_DAYS + 1):
        prev = (today - timedelta(days=back)).strftime("%Y-%m-%d")
        if team in teams_by_date.get(prev, set()):
            return back
    return None


# ── Regular-season history (goalie last start) ───────────────────────────
def team_regular_season_games(team):
    """This team's regular-season games, in date order."""
    games = [g for g in GAMES.values()
             if g["game_type"] == settings.REGULAR_SEASON and team in (g["away"], g["home"])]
    games.sort(key=lambda g: g["date"])
    return games


def last_start(team, season_games, today_str):
    """Starter of the team's most recent finished regular-season game before
    today - the boxscore's starter flag, else the goalie with the most ice
    time (fetch_data.py saved it with the same rule the old get_starters used)."""
    past = [g for g in season_games if g["date"] < today_str and g["state"] in FINAL_STATES]
    if not past:
        return None
    game = past[-1]
    side = "away" if game["away"] == team else "home"
    starter = game["box"]["goalies"][side]["starter_name"]
    if not starter:
        return None
    return {"goalie": starter, "date": game["date"]}


# ── Roster (goalie SV%/GAA + skater usage leaders) ───────────────────────
def _toi_seconds(toi):
    try:
        m, s = str(toi).split(":")
        return int(m) * 60 + int(s)
    except ValueError:
        return 0


def stats_with_team(team):
    """{playerId: stats} for everyone who played for `team` in this season's
    finished regular-season games, summed from the saved boxscores - the
    same "with this team" numbers club-stats/{team}/now gave, under its
    field names: skaters gamesPlayed / avgTimeOnIcePerGame (seconds) /
    shots, goalies gamesPlayed / savePercentage / goalsAgainstAverage.
    A dressed goalie who didn't get on the ice (TOI 0:00) didn't play."""
    skaters, goalies = {}, {}
    for g in GAMES.values():
        if (g["game_type"] != settings.REGULAR_SEASON or g["state"] not in FINAL_STATES
                or team not in (g["away"], g["home"])):
            continue
        box = g["box"]
        for pid, p in box["skaters"].items():
            # Dressed but no ice time (0:00) is not a game played, as in club-stats.
            if p["team"] != team or _toi_seconds(p["toi"]) <= 0:
                continue
            s = skaters.setdefault(int(pid), {"gamesPlayed": 0, "toi": 0, "shots": 0})
            s["gamesPlayed"] += 1
            s["toi"] += _toi_seconds(p["toi"])
            s["shots"] += p["shots"] or 0
        for p in box["goalies"]["away" if g["away"] == team else "home"]["all"]:
            toi = _toi_seconds(p["toi"])
            if toi <= 0:
                continue
            s = goalies.setdefault(p["player_id"], {"gamesPlayed": 0, "toi": 0, "saves": 0,
                                                    "shotsAgainst": 0, "goalsAgainst": 0})
            s["gamesPlayed"] += 1
            s["toi"] += toi
            s["saves"] += p["saves"] or 0
            s["shotsAgainst"] += p["shots_against"] or 0
            s["goalsAgainst"] += p["goals_against"] or 0   # incl. own goals (not shots)
    out = {}
    for pid, s in skaters.items():
        out[pid] = {"gamesPlayed": s["gamesPlayed"], "shots": s["shots"],
                    "avgTimeOnIcePerGame": s["toi"] / s["gamesPlayed"]}
    for pid, s in goalies.items():
        out[pid] = {"gamesPlayed": s["gamesPlayed"],
                    "savePercentage": s["saves"] / s["shotsAgainst"] if s["shotsAgainst"] else None,
                    "goalsAgainstAverage": s["goalsAgainst"] * 3600 / s["toi"]}
    return out


def last_season_stats(stats_raw):
    """Before the first regular-season game: {playerId: stats} from last
    season's league totals (player_stats.json), in the same field names."""
    prev = stats_raw[settings.PRIOR_SEASONS[0]]
    out = {}
    for pid, r in prev["skaters"].items():
        out[int(pid)] = {"gamesPlayed": r.get("gamesPlayed") or 0, "shots": r.get("shots") or 0,
                         "avgTimeOnIcePerGame": r.get("timeOnIcePerGame") or 0}
    for pid, r in prev["goalies"].items():
        out[int(pid)] = {"gamesPlayed": r.get("gamesPlayed") or 0,
                         "savePercentage": r.get("savePct"),
                         "goalsAgainstAverage": r.get("goalsAgainstAverage")}
    return out


def roster_with_stats(team, rosters_raw, last_season=None):
    """Same shape roster_stats.roster_with_stats() returned: {playerId:
    {first_name, last_name, position, group, stats, stat_season}}, or None
    if the team is not in rosters.json. Only players on the current roster;
    one with no stats (hasn't played for this team) gets stats=None."""
    roster = rosters_raw.get(team)
    if roster is None:
        return None
    stats, label = (last_season, "last_season") if last_season is not None else (stats_with_team(team), "current")
    out = {}
    for pid, p in roster.items():
        s = stats.get(int(pid))
        out[int(pid)] = {"first_name": p["first_name"], "last_name": p["last_name"],
                         "position": p["position"], "group": p["group"],
                         "stats": s, "stat_season": label if s else None}
    return out


def goalie_stats_from_roster(team_roster, goalie_name):
    """team_roster is one team's roster_with_stats() output, or None if
    that team's roster fetch failed after retries - treated the same as
    an empty roster here (blank sv_pct/gaa/stat_season), never a crash."""
    if team_roster is None:
        return {"sv_pct": None, "gaa": None, "stat_season": None}
    for identity in team_roster.values():
        if identity["group"] != "goalies":
            continue
        full = f"{identity['first_name']} {identity['last_name']}"
        if full != goalie_name and identity["last_name"] != goalie_name.split()[-1]:
            continue
        s = identity["stats"]
        if s is None:
            return {"sv_pct": None, "gaa": None, "stat_season": None}
        sv = s.get("savePercentage")
        gaa = s.get("goalsAgainstAverage")
        return {
            "sv_pct": round(sv, 3) if sv is not None else None,
            "gaa": round(gaa, 2) if gaa is not None else None,
            "stat_season": identity["stat_season"],
        }
    return {"sv_pct": None, "gaa": None, "stat_season": None}


def usage_leaders(team_roster, n=5):
    """team_roster is one team's roster_with_stats() output, or None if
    that team's roster fetch failed after retries - returns [] in that
    case (blank, same as a team with no qualifying skaters) rather than
    crashing. Only players on the actual current roster are considered;
    a roster player with no stats entry (new signing, rookie) is simply
    not shown - never a substituted number."""
    if team_roster is None:
        return []
    rows = []
    for identity in team_roster.values():
        if identity["group"] == "goalies":
            continue
        s = identity["stats"]
        if s is None:
            continue
        gp = s.get("gamesPlayed", 0)
        if gp <= 0:
            continue
        toi_sec = s.get("avgTimeOnIcePerGame", 0)
        rows.append({
            "player": f"{identity['first_name']} {identity['last_name']}".strip(),
            "position": identity["position"],
            "games_played": gp,
            "toi_per_game": round(toi_sec / 60, 1) if toi_sec else 0.0,
            "shots_per_game": round(s.get("shots", 0) / gp, 2),
            "stat_season": identity["stat_season"],
        })
    rows.sort(key=lambda r: r["toi_per_game"], reverse=True)
    return rows[:n]


def main():
    global GAMES
    now = raw_store.site_now()
    today = now.strftime("%Y-%m-%d")
    date_str = sys.argv[1] if len(sys.argv) > 1 else today
    d = datetime.strptime(date_str, "%Y-%m-%d")
    date_label = f"{d:%A, %B} {d.day}, {d.year}"
    week_key = week_start_of(d.date())
    print(f"Building season board for {date_str} (week of {week_key})...")

    # Saved data must be today's and fresh, or nothing is written.
    keep = f"Keeping the previous {OUTPUT_PATH}."
    GAMES = raw_store.load_or_abort("games", today, keeping=keep)
    rosters_raw = raw_store.load_or_abort("rosters", today, keeping=keep)
    season_started = any(g["game_type"] == settings.REGULAR_SEASON and g["state"] in FINAL_STATES
                         for g in GAMES.values())
    last_season = None if season_started else last_season_stats(
        raw_store.load_or_abort("player_stats", today, keeping=keep))

    schedule_analysis = load_schedule_analysis()

    # ── League-wide weekly workload: every team's games this week ──
    weekly_workload = []
    for team in sorted(FULL_NAMES):
        n = games_this_week(team, schedule_analysis, week_key)
        weekly_workload.append({"team": team, "full_name": FULL_NAMES[team], "games": n or 0})
    weekly_workload.sort(key=lambda t: (-t["games"], t["team"]))
    real_counts = [t["games"] for t in weekly_workload if t["games"] > 0]
    max_games = max(real_counts) if real_counts else 0
    min_games = min(real_counts) if real_counts else 0
    heavy_teams = [t["team"] for t in weekly_workload if t["games"] == max_games] if max_games else []
    light_teams = [t["team"] for t in weekly_workload if t["games"] == min_games] if min_games else []

    games_today = get_schedule(date_str)
    if not games_today:
        print("  No games tonight.")

    playing_teams = sorted(set(g["away"] for g in games_today) | set(g["home"] for g in games_today))

    d0 = datetime.strptime(date_str, "%Y-%m-%d").date()
    teams_by_date = {}
    for back in range(1, LOOKBACK_DAYS + 1):
        ds = (d0 - timedelta(days=back)).strftime("%Y-%m-%d")
        teams_by_date[ds] = get_teams_on_date(ds)

    print(f"  {len(games_today)} games tonight, {len(playing_teams)} teams. Building season history + rosters...")
    season_games_by_team = {}
    roster_by_team = {}
    failed_roster_teams = []
    for team in playing_teams:
        season_games_by_team[team] = team_regular_season_games(team)
        roster = roster_with_stats(team, rosters_raw, last_season)
        if roster is None:
            failed_roster_teams.append(team)
        roster_by_team[team] = roster

    if failed_roster_teams:
        # rosters.json is checked team by team when it is fetched, so a
        # playing team missing from it is a real problem - stop rather than
        # publish a board with usage leaders and goalie stats missing.
        print(f"\nABORTING: no roster in data/raw/rosters.json for {', '.join(failed_roster_teams)}. "
              "Keeping the previous file on disk instead of committing a board with holes in it.")
        sys.exit(1)

    games_out = []
    for g in games_today:
        away, home = g["away"], g["home"]

        away_last = last_start(away, season_games_by_team[away], date_str)
        home_last = last_start(home, season_games_by_team[home], date_str)
        away_goalie = {"goalie": None, "date": None, "sv_pct": None, "gaa": None,
                        "note": "No games played yet this season"}
        if away_last:
            gs = goalie_stats_from_roster(roster_by_team[away], away_last["goalie"])
            away_goalie = {"goalie": away_last["goalie"], "date": away_last["date"], **gs}
        home_goalie = {"goalie": None, "date": None, "sv_pct": None, "gaa": None,
                        "note": "No games played yet this season"}
        if home_last:
            gs = goalie_stats_from_roster(roster_by_team[home], home_last["goalie"])
            home_goalie = {"goalie": home_last["goalie"], "date": home_last["date"], **gs}

        away_rest = rest_days_for(away, d0, teams_by_date)
        home_rest = rest_days_for(home, d0, teams_by_date)

        games_out.append({
            "away": away, "home": home,
            "away_full": FULL_NAMES.get(away, away), "home_full": FULL_NAMES.get(home, home),
            "start_time_utc": g["startTimeUTC"],
            "away_games_this_week": games_this_week(away, schedule_analysis, week_key),
            "home_games_this_week": games_this_week(home, schedule_analysis, week_key),
            "away_rest_days": away_rest, "home_rest_days": home_rest,
            "away_b2b": away_rest == 1, "home_b2b": home_rest == 1,
            "away_goalie": away_goalie, "home_goalie": home_goalie,
            "away_usage_leaders": usage_leaders(roster_by_team[away]),
            "home_usage_leaders": usage_leaders(roster_by_team[home]),
        })

    games_out.sort(key=lambda g: g["start_time_utc"])

    output = {
        "date": date_str, "date_label": date_label,
        "week_start": week_key,
        "generated": now.strftime("%Y-%m-%d %I:%M %p MT"),   # 12-hour; %H with %p gave "14:30 PM"
        "weekly_workload": {
            "teams": weekly_workload,
            "max_games": max_games, "min_games": min_games,
            "heavy_teams": heavy_teams, "light_teams": light_teams,
        },
        "games": games_out,
    }
    atomic_write_json(OUTPUT_PATH, output)

    print(f"\n✓ {OUTPUT_PATH} written — {len(games_out)} games")
    print(f"  This week ({week_key}): heaviest {max_games} games ({', '.join(heavy_teams) or 'n/a'}), "
          f"lightest {min_games} games ({', '.join(light_teams) or 'n/a'})")


if __name__ == "__main__":
    main()
