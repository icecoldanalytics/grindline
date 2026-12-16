#!/usr/bin/env python3
"""
Builds data/player_hub.json: a season-long fantasy reference for every
skater on a current 32-team NHL roster - 3 seasons of points/goals/
assists/shots-per-game, that team's own scoring context, this week's
opponents with their defensive context and last-start goalie, and a
disclosed weekly points projection. Goalies get a separate top-level
"goalies" dict with goalie stats (GP, GS, W/L/OTL, shutouts, SV%, GAA)
for the same three seasons and no projection.

Every player is keyed by NHL playerId (not name) in a single top-level
dict - the "ready for a saved roster" shape a future feature needs: a
user's roster becomes a list of playerIds that the page filters this
dict by. No accounts or storage are built here, just this structure.

Makes no API call. Reads what fetch_data.py saved, each file for today
and less than MAX_AGE_HOURS old (otherwise nothing is written, exit 1):
  - rosters.json       roster membership (trades/call-ups) - a player
                       shows only for the team he is currently on.
  - games.json         the schedule (this week's games), and every
                       finished game's boxscore - the source of each
                       team's last starting goalie, each goalie's last
                       start, and this season's per-player stats.
  - player_stats.json  defenseman blocked shots (nowhere else in the NHL
                       data), and prior-season totals for any player not
                       yet in the cache below.
  - team_stats.json    team scoring/defensive context, this season.

THIS-SEASON STATS are summed per team from the saved regular-season
boxscores, matching what club-stats/{team}/now returned: a player traded
mid-season shows only his games for his CURRENT team. A dressed player
with 0:00 of ice time is not counted as a game played.

PRIOR-SEASON CACHE (data/player_prior_seasons_cache.json): the two
completed prior seasons never change, so each player's totals are stored
once, keyed by playerId, and reused every run. A player missing from the
cache (new call-up) is filled from player_stats.json's league-wide season
rows, where a traded player already appears as one combined row. A cache
entry written before goalie fields existed (no "wins" key) is refilled.

SEASON ROLLOVER: update SEASON / PRIOR_SEASONS in settings.py when a new
season starts (move current into prior, drop the oldest).

PRESEASON HANDLING: before SEASON_START, "this calendar week" has zero
real games, which would read as "every player is bad." So before then the
week shown is the season-opening week (the one containing SEASON_START),
and the output carries a "preseason" flag and "season_start" date so the
page can say so. (team_stats is empty until the first regular-season game;
team context is then blank, tagged team_stat_season null.)

LAST START (per goalie): the date of the most recent saved boxscore where
he is flagged starter - his own last start, not his team's last game, so
a backup who has not played in weeks does not inherit the starter's date.
Regular season first, preseason as a fallback. Only the starter flag
counts (preseason boxscores often lack it, and the game isn't counted as
a start either, as before). Reported as a fact with its date, never a
prediction - the NHL has no pregame confirmed-starter data.

Projection formula (also shown on the page):
  weight_this_season   = min(games_played_this_season / 20, 1)
  blended_points_per_game = weight_this_season * this_season_ppg
                             + (1 - weight_this_season) * prior_ppg
  projected_points_this_week = blended_points_per_game * games_this_week
prior_ppg is pooled across both prior seasons and needs MIN_POOLED_GAMES
games to be used; with no qualifying games in either season the
projection is null (blank on the page, never a fabricated zero). Goalies
get no projection: start/scoring isn't points-based or predictable here.

Run:  python .github/scripts/prod/build_player_hub.py
Writes data/player_hub.json and updates data/player_prior_seasons_cache.json.
"""
import json
import os
import sys
from datetime import datetime, timedelta

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
from io_utils import atomic_write_json, sanity_check_or_abort
from names import FULL_NAMES, normalize_name
from api_fetch import injuries

SEASON = settings.SEASON
SEASON_LABEL = settings.SEASON_LABEL
SEASON_START = settings.SEASON_START
PRIOR_SEASONS = list(settings.PRIOR_SEASONS)
PRIOR_SEASON_LABELS = {s: settings.season_label(s) for s in PRIOR_SEASONS}
ALL_SEASON_LABELS = {SEASON: SEASON_LABEL, **PRIOR_SEASON_LABELS}
MIN_POOLED_GAMES = 20  # minimum games, pooled across both prior seasons, before a prior-season rate is shown at all
OUTPUT_PATH = settings.data_path("player_hub")
CACHE_PATH = settings.data_path("player_prior_seasons_cache")
MAX_AGE_HOURS = settings.MAX_AGE_HOURS_DAILY
FINAL_STATES = ("OFF", "FINAL")
GAMES = {}          # games.json data          } loaded once in main()
PLAYER_STATS = {}   # player_stats.json data   }

EMPTY_SEASON = {"games_played": 0, "points": 0, "goals": 0, "assists": 0,
                 "shots": 0, "shots_against": 0, "goals_against": 0,
                 # Goalie-only fields, always present (default 0) so skater
                 # and goalie raw dicts share one shape - a skater's entry
                 # simply never has these read.
                 "games_started": 0, "wins": 0, "losses": 0, "ot_losses": 0,
                 "shutouts": 0, "toi_seconds": 0,
                 # Defenseman-only field (see blocked_shots_by_season) -
                 # left at 0 for forwards, who never get a real value merged
                 # in; the page only displays this column for defensemen, so
                 # a forward's 0 here is never shown as if it meant something.
                 "blocked_shots": 0}

PROJECTION_FORMULA = (
    "Projected points this week = blended points/game x games this week. "
    "Blend weight on this season = min(games played this season / 20, 1); "
    "the rest of the weight is points/game pooled across the two prior "
    f"seasons combined ({PRIOR_SEASON_LABELS[PRIOR_SEASONS[0]]} + "
    f"{PRIOR_SEASON_LABELS[PRIOR_SEASONS[1]]}), not last season alone, so a "
    "small sample in one season can't dominate the blend - that pooled rate "
    f"requires at least {MIN_POOLED_GAMES} games across those two seasons "
    "combined; below that it's blank, same as a player with no NHL history. "
    "Early in the season the projection leans on the pooled prior rate; by "
    "20 games played this season it is entirely this season's rate."
)


def load_cache():
    if os.path.exists(CACHE_PATH):
        with open(CACHE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def load_previous_output():
    """The last successfully-written player_hub.json, the baseline for
    sanity_check_or_abort's "did this run lose most of its data" guard.
    None on a first-ever run, or if the existing file is unreadable - both
    treated as "nothing to compare against," not an error."""
    if not os.path.exists(OUTPUT_PATH):
        return None
    try:
        with open(OUTPUT_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"  could not read previous {OUTPUT_PATH} for comparison: {e}")
        return None


def build_injury_lookup(today_str):
    """Finding #32: {(team, normalized full name): injury dict} from the saved
    ESPN injuries feed, so every rostered player in player_hub.json carries an
    injury status when ESPN lists one. ESPN names/ids don't match NHL player
    ids, so we match on (NHL team abbrev, normalized full name) - the same
    name-folding update_fantasy uses. ALL listed statuses are kept (IR, Out,
    AND Day-To-Day), so a player is shown WITH his status, never dropped."""
    players = injuries.players_from_raw(
        raw_store.load_or_abort("injuries", today_str, keeping=f"Keeping the previous {OUTPUT_PATH}."))
    lookup = {}
    for p in players:
        key = (p.team, normalize_name(p.player))
        # First listing wins if ESPN ever double-lists a name (shouldn't).
        lookup.setdefault(key, {
            "status": p.status,
            "injury": p.injury,
            "return_date": p.return_date,
            "comment": p.comment,
        })
    print(f"  injuries: {len(lookup)} player(s) with a listed status")
    return lookup


def injury_for(injury_lookup, team, first_name, last_name):
    """The injury dict for a rostered player, or None if ESPN lists none."""
    return injury_lookup.get((team, normalize_name(f"{first_name} {last_name}")))


def _player_hub_count(obj):
    """players + goalies in a hub-shaped object. Works on both the previous
    file ({"players": {...}, "goalies": {...}}) and the in-memory
    {"players": players_out, "goalies": goalies_out} passed at write time."""
    return len(obj.get("players", {})) + len(obj.get("goalies", {}))


def check_all_teams_or_abort(rosters):
    """rosters.json is checked team by team when it is fetched; a team
    missing from it here is a real problem - stop rather than publish a
    hub with a whole team gone (the old per-team carry-over from the
    previous file and the 24-of-32 floor were for failed live fetches)."""
    missing = sorted(set(FULL_NAMES) - set(rosters))
    if missing:
        print(f"\nABORTING: no roster in data/raw/rosters.json for {', '.join(missing)}. "
              f"Keeping the previous {OUTPUT_PATH}.")
        sys.exit(1)


def cache_entry_has_goalie_fields(entry):
    """True if every PRIOR_SEASONS row in this cache entry already has
    the goalie fields (wins, as a sentinel key). A cache entry written
    before goalie support was added won't have them - re-fetching those
    (rather than silently reading 0 for a real career total) is a
    one-time cost, same as any other "uncached" player on a fresh run."""
    return all("wins" in entry.get(sid, {}) for sid in PRIOR_SEASONS)


def cache_entry_has_all_prior_seasons(entry):
    """Finding #48: True if this cache entry has a row for every current
    PRIOR_SEASONS id. A cache written last season is keyed by last season's
    prior-season ids, so after a season rollover an entry is missing the new
    prior-season key and `prior[sid]` would KeyError. Rebuilding a stale
    entry re-reads it from player_stats.json (prior_seasons_from_stats) - the
    same one-time cost as any uncached player, and the goalie guard above
    already relies on the same per-entry check."""
    return all(sid in entry for sid in PRIOR_SEASONS)


def week_bounds(anchor_date):
    """Monday-Sunday of the calendar week containing anchor_date - same
    definition build_schedule_analysis.py's week_start() uses."""
    d = anchor_date.date() if hasattr(anchor_date, "date") else anchor_date
    monday = d - timedelta(days=d.weekday())
    sunday = monday + timedelta(days=6)
    return monday.strftime("%Y-%m-%d"), sunday.strftime("%Y-%m-%d")


def team_summary(team_stats_raw):
    """{abbrev: {...}} from team_stats.json (team/summary, this season,
    already keyed by abbreviation) - same rounding as before."""
    out = {}
    for abbrev, row in team_stats_raw.items():
        out[abbrev] = {
            "goals_for_per_game": round(row.get("goalsForPerGame") or 0, 2),
            "goals_against_per_game": round(row.get("goalsAgainstPerGame") or 0, 2),
            "power_play_pct": round(row.get("powerPlayPct") or 0, 3),
            "penalty_kill_pct": round(row.get("penaltyKillPct") or 0, 3),
            "games_played": row.get("gamesPlayed") or 0,
        }
    return out


def fetch_team_schedule(team):
    """This team's games of every type from games.json, in date order, in
    the club-schedule-season field names the code below reads."""
    games = [g for g in GAMES.values() if team in (g["away"], g["home"])]
    games.sort(key=lambda g: (g["date"], g["start_time_utc"] or "", g["game_id"]))
    return [{"id": g["game_id"], "gameType": g["game_type"], "gameDate": g["date"],
             "gameState": g["state"], "awayTeam": {"abbrev": g["away"]},
             "homeTeam": {"abbrev": g["home"]}} for g in games]


def current_season_stats(team):
    """{playerId: EMPTY_SEASON-shaped dict} for skaters AND goalies who
    played for `team` this regular season - summed from the saved
    boxscores, the same "with this team" totals club-stats/{team}/now gave
    (a player traded mid-season: only his games for this team). Empty
    before the first regular-season game, so every player shows 0 games
    this season, never last season's numbers relabeled.

    A game counts as played only with ice time (dressed at 0:00 is not).
    Goalies: started = the boxscore's starter; W/L/OTL from the boxscore
    decision; a shutout = no goal against and no other goalie of his on
    the ice (the NHL credits one in a shootout loss too)."""
    out = {}
    for g in GAMES.values():
        if (g["game_type"] != settings.REGULAR_SEASON or g["state"] not in FINAL_STATES
                or team not in (g["away"], g["home"])):
            continue
        box = g["box"]
        for pid, p in box["skaters"].items():
            # Dressed but no ice time (0:00) is not a game played, as in club-stats.
            if p["team"] != team or parse_toi_seconds(p["toi"]) <= 0:
                continue
            s = out.setdefault(int(pid), dict(EMPTY_SEASON))
            s["games_played"] += 1
            for f in ("points", "goals", "assists", "shots"):
                s[f] += p[f] or 0
        side = box["goalies"]["away" if g["away"] == team else "home"]
        played = [p for p in side["all"] if parse_toi_seconds(p["toi"]) > 0]
        for p in played:
            s = out.setdefault(p["player_id"], dict(EMPTY_SEASON))
            s["games_played"] += 1
            s["games_started"] += p["player_id"] == side["starter_id"]
            s["shots_against"] += p["shots_against"] or 0
            s["goals_against"] += p["goals_against"] or 0
            s["toi_seconds"] += parse_toi_seconds(p["toi"])
            s["wins"] += p["decision"] == "W"
            s["losses"] += p["decision"] == "L"
            s["ot_losses"] += p["decision"] == "O"
            # NHL rule: the only goalie of his side to play, no goal against -
            # a shootout loss counts too (shootout goals are not goals against).
            s["shutouts"] += (not p["goals_against"] and len(played) == 1)
    return out


def parse_toi_seconds(s):
    """'MM:SS' (or 'M:SS') -> total seconds. Used for both a single
    boxscore's TOI and a landing page season row's cumulative TOI - same
    format either way."""
    try:
        m, sec = s.split(":")
        return int(m) * 60 + int(sec)
    except Exception:
        return 0


def get_starter_id(game_id, team):
    """Starting goalie's playerId for `team` in this game, from the saved
    boxscore - the starter flag, falling back to whichever goalie logged
    the most TOI if neither is flagged (confirmed live this happens in
    preseason boxscores; fetch_data.py applies the same rule)."""
    g = GAMES.get(str(game_id))
    if not g or not g.get("box"):
        return None
    return g["box"]["goalies"]["away" if g["away"] == team else "home"]["starter_id"]


def goalie_last_starts():
    """{playerId: date} - the date each goalie last started, from the
    saved boxscores, not just his team's most recent game - a backup who
    hasn't played in weeks must not inherit the starter's date. Only a
    boxscore's starter FLAG counts (the same starts his own game-log
    counted - preseason boxscores often have no flag, and the game-log
    then shows no start either; no most-ice-time guess here). This
    season's regular season first, falling back to this season's
    preseason if he has no regular-season start. Never a PRIOR season -
    games.json holds only this one."""
    out = {}
    for game_type in (settings.REGULAR_SEASON, settings.PRESEASON):
        found = {}
        for g in GAMES.values():
            if g["game_type"] != game_type or not g.get("box"):
                continue
            for side in g["box"]["goalies"].values():
                for p in side["all"]:
                    pid = p["player_id"]
                    if p["starter"] is True and g["date"] > found.get(pid, ""):
                        found[pid] = g["date"]
        for pid, date in found.items():
            out.setdefault(pid, date)
    return out


def most_recent_completed_game(schedule, today_str):
    """Most recent completed game of ANY type as of today - preseason
    counts here, since it's the only signal available before the
    regular season starts."""
    past = [g for g in schedule if g["gameDate"] < today_str and g.get("gameState") in FINAL_STATES]
    return past[-1] if past else None


def prior_seasons_from_stats(player_id):
    """{season_id: EMPTY_SEASON-shaped dict} for PRIOR_SEASONS, from the
    league-wide season stats in player_stats.json - replaces the
    player/{id}/landing call for a player missing from the cache. A
    player traded during a season has one row there covering all his
    teams, the same total the landing page's per-team rows summed to.
    A player with no row for a season (not in the NHL then) gets zeros."""
    out = {}
    pid = str(player_id)
    for season_id in PRIOR_SEASONS:
        season = PLAYER_STATS.get(season_id, {})
        row = season.get("skaters", {}).get(pid) or season.get("goalies", {}).get(pid) or {}
        out[season_id] = {
            "games_played": row.get("gamesPlayed") or 0,
            "points": row.get("points") or 0,
            "goals": row.get("goals") or 0,
            "assists": row.get("assists") or 0,
            "shots": row.get("shots") or 0,
            "shots_against": row.get("shotsAgainst") or 0,
            "goals_against": row.get("goalsAgainst") or 0,
            "games_started": row.get("gamesStarted") or 0,
            "wins": row.get("wins") or 0,
            "losses": row.get("losses") or 0,
            "ot_losses": row.get("otLosses") or 0,
            "shutouts": row.get("shutouts") or 0,
            "toi_seconds": int(row.get("timeOnIce") or 0) if "goalieFullName" in row else 0,
        }
    return out


def blocked_shots_by_season(season):
    """{playerId: total blocked shots} for every defenseman in this season,
    from player_stats.json (skater/realtime merged in - the only place the
    NHL has blocked shots). League totals, as the old bulk call gave."""
    rows = PLAYER_STATS.get(season, {}).get("skaters", {})
    return {int(pid): r.get("blockedShots") or 0 for pid, r in rows.items()
            if r.get("positionCode") == "D"}


def rate_stats(raw):
    """EMPTY_SEASON-shaped raw counts -> the display shape (label filled
    in by the caller), with points_per_game/shots_per_game/save_pct null
    (never 0) when games_played is 0.

    blocked_shots reads via .get(), not raw["blocked_shots"], because
    this same function is also called with raw cache entries that
    predate that field (any dict written before blocked-shots support
    existed) - safe specifically because the only two callers are the
    last-starting-goalie lookup (never a defenseman, a 0 here is never
    displayed) and the main skater loop, which always merges a freshly
    bulk-fetched real value in for a defenseman BEFORE calling this - so
    this default never masks a real defenseman's actual total."""
    gp = raw["games_played"]
    save_pct = None
    if raw["shots_against"] > 0:
        save_pct = round((raw["shots_against"] - raw["goals_against"]) / raw["shots_against"], 3)
    return {
        "games_played": gp, "points": raw["points"], "goals": raw["goals"], "assists": raw["assists"],
        "shots": raw["shots"], "blocked_shots": raw.get("blocked_shots", 0),
        "points_per_game": round(raw["points"] / gp, 3) if gp else None,
        "shots_per_game": round(raw["shots"] / gp, 3) if gp else None,
        "save_pct": save_pct,
    }


def rate_stats_goalie(raw):
    """EMPTY_SEASON-shaped raw counts -> a goalie's display shape. No
    projection, no derived "value" number - just the real counting
    stats plus two derived rates that ARE honestly computable from raw
    counts: save_pct from shots_against/goals_against (identical
    definition to rate_stats' save_pct), and GAA from goals_against and
    total TOI (goals per 60 minutes - NOT goals_against/games_played,
    which would be a different and less standard number). Both are null,
    never 0, when there's no relevant playing time to compute them from -
    same "blank means no data" rule as everywhere else in this file."""
    gaa = None
    if raw["toi_seconds"] > 0:
        gaa = round(raw["goals_against"] * 3600 / raw["toi_seconds"], 2)
    save_pct = None
    if raw["shots_against"] > 0:
        save_pct = round((raw["shots_against"] - raw["goals_against"]) / raw["shots_against"], 3)
    return {
        "games_played": raw["games_played"],
        "games_started": raw["games_started"],
        "wins": raw["wins"],
        "losses": raw["losses"],
        "ot_losses": raw["ot_losses"],
        "shutouts": raw["shutouts"],
        "save_pct": save_pct,
        "gaa": gaa,
    }


def project_points(this_raw, prior_raw_list):
    """prior_raw_list: one EMPTY_SEASON-shaped raw dict per PRIOR_SEASONS
    entry, POOLED together (games and points summed across both prior
    seasons) rather than using the single most recent prior season alone
    - confirmed live that a one-game flare-up (Oliver Bonk: 1 GP, 2 Pts
    in 2025-26 alone, a 2.00 PPG that out-projected McDavid) can otherwise
    dominate the blend. The pooled rate requires at least MIN_POOLED_GAMES
    games across the two prior seasons combined; below that it's null
    (blank on the page), the same treatment a true rookie with zero prior
    games already gets - a few-game sample isn't meaningfully different
    from no sample.

    Returns (blended_ppg, weight_this_season, prior_ppg, prior_games_pooled).
    """
    this_rate = rate_stats(this_raw)
    gp_this = this_raw["games_played"]
    ppg_this = this_rate["points_per_game"]

    prior_gp = sum(r["games_played"] for r in prior_raw_list)
    prior_pts = sum(r["points"] for r in prior_raw_list)
    ppg_prior = round(prior_pts / prior_gp, 3) if prior_gp >= MIN_POOLED_GAMES else None

    if ppg_this is None and ppg_prior is None:
        return None, 0.0, ppg_prior, prior_gp

    weight_this = min(gp_this / 20, 1)
    if ppg_this is None:
        blended = ppg_prior
        weight_this = 0.0
    elif ppg_prior is None:
        blended = ppg_this
        weight_this = 1.0
    else:
        blended = weight_this * ppg_this + (1 - weight_this) * ppg_prior
    return round(blended, 3), round(weight_this, 3), ppg_prior, prior_gp


def build_team_context(team, team_stats_current, team_stats_last, schedule, week_start, week_end,
                        last_start_cache, today_str=None):
    stats = team_stats_current.get(team)
    stat_season = "current"
    if not stats or stats.get("games_played", 0) == 0:
        stats = team_stats_last.get(team)
        stat_season = "last_season"
    if not stats:
        stats = {"goals_for_per_game": None, "goals_against_per_game": None,
                  "power_play_pct": None, "penalty_kill_pct": None}
        stat_season = None

    week_games = []
    games_played = games_left = 0
    for g in schedule:
        if g.get("gameType") != 2:
            continue
        if not (week_start <= g["gameDate"] <= week_end):
            continue
        opponent = g["awayTeam"]["abbrev"] if g["homeTeam"]["abbrev"] == team else g["homeTeam"]["abbrev"]
        home = g["homeTeam"]["abbrev"] == team

        opp_stats = team_stats_current.get(opponent)
        opp_stat_season = "current"
        if not opp_stats or opp_stats.get("games_played", 0) == 0:
            opp_stats = team_stats_last.get(opponent)
            opp_stat_season = "last_season"

        # Finding #33: "projected points this week" counted the whole Mon-Sun
        # week, including games already played by midweek. Tag each game as
        # played vs. remaining (by date), so consumers project only the games
        # LEFT and can show games-played / games-left. A game ON today counts
        # as remaining (it hasn't been played yet when the hub builds, ~morning).
        played = today_str is not None and g["gameDate"] < today_str
        if played:
            games_played += 1
        else:
            games_left += 1

        entry = {
            "date": g["gameDate"], "opponent": opponent, "home": home,
            "played": played,
            "opponent_goals_against_per_game": opp_stats.get("goals_against_per_game") if opp_stats else None,
            "opponent_penalty_kill_pct": opp_stats.get("penalty_kill_pct") if opp_stats else None,
            "opponent_stat_season": opp_stat_season if opp_stats else None,
            "last_start": last_start_cache.get(opponent),
        }
        week_games.append(entry)

    return {
        "full_name": FULL_NAMES.get(team, team),
        "goals_for_per_game": stats.get("goals_for_per_game"),
        "power_play_pct": stats.get("power_play_pct"),
        "team_stat_season": stat_season,
        "week_games": week_games,
        # Finding #33: counts so the page/GM report can show "N played, M left"
        # and project on the M remaining rather than the whole week.
        "games_played": games_played,
        "games_left": games_left,
    }


def main():
    global GAMES, PLAYER_STATS
    print(f"Building player hub for {SEASON_LABEL}...")
    now = raw_store.site_now()
    today = now.replace(tzinfo=None)
    today_str = today.strftime("%Y-%m-%d")

    # Saved data must be today's and fresh, or nothing is written.
    keep = f"Keeping the previous {OUTPUT_PATH}."
    GAMES = raw_store.load_or_abort("games", today_str, keeping=keep)
    PLAYER_STATS = raw_store.load_or_abort("player_stats", today_str, keeping=keep)
    rosters_raw = raw_store.load_or_abort("rosters", today_str, keeping=keep)
    team_stats_raw = raw_store.load_or_abort("team_stats", today_str, keeping=keep)
    injury_lookup = build_injury_lookup(today_str)  # finding #32
    check_all_teams_or_abort(rosters_raw)
    is_preseason = today_str < SEASON_START
    anchor = datetime.strptime(SEASON_START, "%Y-%m-%d") if is_preseason else today
    week_start, week_end = week_bounds(anchor)
    print(f"Preseason: {is_preseason}. Week shown: {week_start} to {week_end}"
          + (" (season-opening week - today's calendar week has no real games yet)" if is_preseason else ""))

    cache = load_cache()
    print(f"Prior-season cache loaded: {len(cache)} players already cached")

    previous_output = load_previous_output()

    # team_stats.json holds this season only. Last season's team rates were
    # used only for a team with no games yet this season (preseason) - see
    # the note on fetch_team_stats in the migration report.
    team_stats_current = team_summary(team_stats_raw)
    team_stats_last = {}
    print(f"  current season: {len(team_stats_current)} teams with games played")

    blocked = {sid: blocked_shots_by_season(sid) for sid in [SEASON] + PRIOR_SEASONS}
    for sid in blocked:
        print(f"  {sid}: {len(blocked[sid])} defensemen with a blocked-shots total")

    teams = sorted(FULL_NAMES)
    schedules = {}
    rosters = {}
    current_by_team = {}
    last_start_cache = {}
    last_start_by_goalie = goalie_last_starts()

    print(f"Building schedules + rosters + current-season stats for {len(teams)} teams...")
    for team in teams:
        schedules[team] = fetch_team_schedule(team)
        rosters[team] = {int(pid): {"first_name": p["first_name"], "last_name": p["last_name"],
                                    "position": p["position"], "group": p["group"]}
                         for pid, p in rosters_raw[team].items()}
        current_by_team[team] = current_season_stats(team)

    print("Finding each team's last starting goalie (most recent completed game)...")
    for team in teams:
        game = most_recent_completed_game(schedules[team], today_str)
        if not game:
            last_start_cache[team] = None
            continue
        starter_id = get_starter_id(game["id"], team)
        if not starter_id:
            last_start_cache[team] = None
            continue
        identity = rosters[team].get(starter_id)
        pid_str = str(starter_id)
        if pid_str not in cache or not cache_entry_has_all_prior_seasons(cache[pid_str]):
            cache[pid_str] = prior_seasons_from_stats(starter_id)  # finding #48: rebuild stale (rolled-over) entries
        prior = cache.get(pid_str, {s: dict(EMPTY_SEASON) for s in PRIOR_SEASONS})
        current_raw = current_by_team[team].get(starter_id, dict(EMPTY_SEASON))
        rate = rate_stats(current_raw)
        stat_season = "current"
        if rate["save_pct"] is None or current_raw["games_played"] == 0:
            rate = rate_stats(prior[PRIOR_SEASONS[0]])
            stat_season = "last_season"
        name = f"{identity['first_name']} {identity['last_name']}".strip() if identity else "Unknown"
        last_start_cache[team] = {
            "player_id": starter_id, "name": name,
            "sv_pct": rate["save_pct"], "stat_season": stat_season if rate["save_pct"] is not None else None,
            "date": game["gameDate"],
        }
        print(f"  {team}: last start {name} on {game['gameDate']} "
              f"({rate['save_pct'] if rate['save_pct'] is not None else '—'} SV%, {stat_season})")

    print("Building team context...")
    teams_out = {}
    for team in teams:
        teams_out[team] = build_team_context(
            team, team_stats_current, team_stats_last, schedules[team],
            week_start, week_end, last_start_cache, today_str=today_str
        )

    print("Building every rostered skater's 3-season stats...")
    players_out = {}
    total_skaters = sum(
        1 for team in teams for identity in rosters[team].values() if identity["group"] != "goalies"
    )
    print(f"  {total_skaters} rostered skaters across {len(teams)} teams")

    cache_fills = 0
    for team in teams:
        games_this_week = len(teams_out[team]["week_games"])
        games_played = teams_out[team]["games_played"]
        games_left = teams_out[team]["games_left"]
        for player_id, identity in rosters[team].items():
            if identity["group"] == "goalies":
                continue
            pid_str = str(player_id)
            if pid_str not in cache or not cache_entry_has_all_prior_seasons(cache[pid_str]):
                cache[pid_str] = prior_seasons_from_stats(player_id)  # finding #48: rebuild stale (rolled-over) entries
                cache_fills += 1

            prior = cache.get(pid_str, {s: dict(EMPTY_SEASON) for s in PRIOR_SEASONS})
            current_raw = dict(current_by_team[team].get(player_id, dict(EMPTY_SEASON)))

            is_defenseman = identity["group"] == "defensemen"
            if is_defenseman:
                current_raw["blocked_shots"] = blocked[SEASON].get(player_id, 0)

            seasons = {SEASON: {**rate_stats(current_raw), "label": SEASON_LABEL}}
            for sid in PRIOR_SEASONS:
                # Copy before mutating - prior[sid] is a reference into the
                # shared cache dict, which must never carry blocked_shots
                # (that field is bulk-refetched every run, not cached).
                prior_raw = dict(prior[sid])
                if is_defenseman:
                    prior_raw["blocked_shots"] = blocked[sid].get(player_id, 0)
                seasons[sid] = {**rate_stats(prior_raw), "label": ALL_SEASON_LABELS[sid]}
            for sid in seasons:
                seasons[sid].pop("save_pct", None)

            prior_raw_list = [prior[sid] for sid in PRIOR_SEASONS]
            blended_ppg, weight_this, prior_ppg, prior_gp_pooled = project_points(current_raw, prior_raw_list)
            projected = round(blended_ppg * games_this_week, 2) if blended_ppg is not None else None

            players_out[pid_str] = {
                "name": f"{identity['first_name']} {identity['last_name']}".strip(),
                "team": team,
                "position": identity["position"],
                # Finding #32: injured players stay listed but carry their
                # status (None when ESPN lists no injury for them).
                "injury_status": injury_for(injury_lookup, team,
                                            identity["first_name"], identity["last_name"]),
                "seasons": seasons,
                "projection": {
                    "games_this_week": games_this_week,
                    # Finding #33: expose played vs. remaining so the page can
                    # show "N of M played". projected_points still spans the
                    # whole week (games_this_week) by design - not reduced to
                    # games_left - so the headline projection is unchanged.
                    "games_played": games_played,
                    "games_left": games_left,
                    "weight_this_season": weight_this,
                    "prior_points_per_game": prior_ppg,
                    "prior_games_pooled": prior_gp_pooled,
                    "blended_points_per_game": blended_ppg,
                    "projected_points": projected,
                },
            }

    print(f"Added to the prior-seasons cache from player_stats.json: {cache_fills} "
          f"(of {total_skaters} skaters - the rest already cached)")

    print("Building every rostered goalie's 3-season stats...")
    goalies_out = {}
    total_goalies = sum(
        1 for team in teams for identity in rosters[team].values() if identity["group"] == "goalies"
    )
    print(f"  {total_goalies} rostered goalies across {len(teams)} teams")

    goalie_cache_fills = 0
    for team in teams:
        games_this_week = len(teams_out[team]["week_games"])
        games_played = teams_out[team]["games_played"]
        games_left = teams_out[team]["games_left"]
        for player_id, identity in rosters[team].items():
            if identity["group"] != "goalies":
                continue
            pid_str = str(player_id)
            if pid_str not in cache or not cache_entry_has_goalie_fields(cache[pid_str]):
                cache[pid_str] = prior_seasons_from_stats(player_id)
                goalie_cache_fills += 1

            prior = cache.get(pid_str, {s: dict(EMPTY_SEASON) for s in PRIOR_SEASONS})
            current_raw = current_by_team[team].get(player_id, dict(EMPTY_SEASON))

            seasons = {SEASON: {**rate_stats_goalie(current_raw), "label": SEASON_LABEL}}
            for sid in PRIOR_SEASONS:
                seasons[sid] = {**rate_stats_goalie(prior[sid]), "label": ALL_SEASON_LABELS[sid]}

            last_start_date = last_start_by_goalie.get(player_id)

            goalies_out[pid_str] = {
                "name": f"{identity['first_name']} {identity['last_name']}".strip(),
                "team": team,
                "position": identity["position"],
                # Finding #32: injured goalies stay listed but carry their status.
                "injury_status": injury_for(injury_lookup, team,
                                            identity["first_name"], identity["last_name"]),
                "seasons": seasons,
                "games_this_week": games_this_week,
                "games_played": games_played,   # finding #33
                "games_left": games_left,       # finding #33
                "last_start_date": last_start_date,
            }

    print(f"Goalies added to the prior-seasons cache from player_stats.json: {goalie_cache_fills} "
          f"(of {total_goalies} goalies - the rest already cached)")

    save_cache(cache)

    sanity_check_or_abort(
        previous_output,
        {"players": players_out, "goalies": goalies_out},
        count=_player_hub_count,
        noun="players/goalies",
    )

    output = {
        "generated": now.strftime("%Y-%m-%d %H:%M"),     # MT (was the runner's clock, UTC on GitHub)
        "season": SEASON,
        "season_label": SEASON_LABEL,
        "prior_seasons": PRIOR_SEASONS,
        "preseason": is_preseason,
        "season_start": SEASON_START,
        "week_start": week_start,
        "week_end": week_end,
        "projection_formula": PROJECTION_FORMULA,
        "stale_teams": [],     # kept for the page; rosters.json has every team or the run stops
        "teams": teams_out,
        "players": players_out,
        "goalies": goalies_out,
    }

    os.makedirs(settings.DATA_DIR, exist_ok=True)
    atomic_write_json(OUTPUT_PATH, output)

    print(f"\n{'='*60}")
    print(f"Wrote {len(players_out)} skaters and {len(goalies_out)} goalies across {len(teams_out)} teams to {OUTPUT_PATH}")


def save_cache(cache):
    atomic_write_json(CACHE_PATH, cache)


if __name__ == "__main__":
    main()
