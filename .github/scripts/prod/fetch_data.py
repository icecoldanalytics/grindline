#!/usr/bin/env python3
"""
Fetches each shared source once and saves it to data/raw/<dataset>.json
(see api_fetch/raw_store.py). Every other job reads these files instead of
calling the APIs. Only new data is fetched: past seasons and finished
games' boxscores are fetched once and kept.

Datasets
  games         NHL club-schedule-season x32 (whole season, results so far)
                + boxscore for each game finished since the last run
  live_scores   NHL score/{today}                 (Live Scores job, every run)
  rosters       NHL roster/{team}/current x32
  player_stats  NHL stats skater/summary, skater/realtime, goalie/summary
                (this season daily; past seasons once)
  team_stats    NHL stats team/summary
  injuries      ESPN NHL injuries
  odds_h2h      The Odds API moneylines, every book, 1 call
  odds_props    The Odds API events + tonight's games x settings.PROP_MARKETS

Usage
  python fetch_data.py                 every dataset
  python fetch_data.py games rosters   only these

Errors
  games, rosters, player_stats, team_stats and injuries are strict: ANY
  error (a call that fails after retries, or data that fails that dataset's
  checks) fails the dataset. It is tried once more after 10 minutes
  (settings.DATASET_RETRY_DELAY_SECONDS); if that fails too, it stops the
  whole run. Nothing is saved for that dataset,
  the datasets after it are not fetched, the error goes to
  data/raw/error_log.json and the manifest, and the script exits 1.
  live_scores, odds_h2h and odds_props are not strict: no 10-minute retry;
  if one fails, its previous file is kept, the error is logged the same way,
  the run continues and the script exits 1 at the end. A failed prop market
  call is logged and the rest of odds_props is still saved.
"""
import sys
import time

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
from api_fetch import injuries, nhl_boxscore, nhl_club_schedule, nhl_roster, nhl_scores, nhl_stats, odds_h2h, odds_props, transport
from api_fetch.teams import TEAMS
from names import FULL_NAMES

FINAL_STATES = {"OFF", "FINAL"}


def _previous_data(name):
    """Data of the last saved file, or {} on a first run."""
    try:
        return raw_store.load(name)["data"]
    except raw_store.RawDataError:
        return {}


class DatasetError(Exception):
    """A dataset could not be built. `failures` holds the FetchResults
    (endpoint, status code, the service's reply) for the error log."""

    def __init__(self, reason, failures=None):
        super().__init__(reason)
        self.reason = reason
        self.failures = failures or []


# Datasets whose failure stops the run immediately.
CRITICAL = {"games", "rosters", "player_stats", "team_stats", "injuries"}

# Sanity floors for the roster checks.
MIN_ROSTER_PLAYERS = 18
MIN_ROSTER_GOALIES = 1


# --- games ---------------------------------------------------------------------

def _game_row(g):
    away, home = g.get("awayTeam", {}), g.get("homeTeam", {})
    return {
        "game_id": g["id"],
        "season": str(g.get("season", "")),
        "game_type": g.get("gameType"),
        "date": g.get("gameDate"),                 # NHL's own (US Eastern) game date
        "start_time_utc": g.get("startTimeUTC"),
        "away": away.get("abbrev"),
        "home": home.get("abbrev"),
        "state": g.get("gameState"),
        # Finding #37: NHL marks a postponed/cancelled game with
        # gameScheduleState (PPD/CNCL/SUSP) while gameState often stays FUT,
        # so it otherwise looks like a normal game. Captured here so rest/B2B
        # counting can skip it. "OK" means a normal, scheduled game.
        "schedule_state": g.get("gameScheduleState"),
        "away_score": away.get("score"),
        "home_score": home.get("score"),
        "outcome": (g.get("gameOutcome") or {}).get("lastPeriodType"),   # REG / OT / SO
        "box": None,
    }


def _box_row(box):
    pbs = box.get("playerByGameStats", {})
    goalies, skaters = {}, {}
    for side, key in (("awayTeam", "away"), ("homeTeam", "home")):
        team = box.get(side, {}).get("abbrev")
        starter = nhl_boxscore.starting_goalie(box, side)
        goalies[key] = {
            "starter_id": starter["player_id"] if starter else None,
            "starter_name": starter["name"] if starter else None,
            "all": [{"player_id": g.get("playerId"),
                     "name": (g.get("name") or {}).get("default"),
                     "starter": g.get("starter"),
                     "toi": g.get("toi"),
                     "shots_against": g.get("shotsAgainst"),
                     "saves": g.get("saves"),
                     # Not always shots_against - saves: an own goal counts
                     # against the goalie without being a shot on him.
                     "goals_against": g.get("goalsAgainst"),
                     "decision": g.get("decision")}
                    for g in pbs.get(side, {}).get("goalies", [])],
        }
        for group in ("forwards", "defense"):
            for p in pbs.get(side, {}).get(group, []):
                skaters[str(p.get("playerId"))] = {
                    "name": (p.get("name") or {}).get("default"),
                    "team": team,
                    "position": p.get("position"),
                    "goals": p.get("goals", 0),
                    "assists": p.get("assists", 0),
                    "points": p.get("points", 0),
                    "shots": p.get("sog", 0),
                    "toi": p.get("toi"),
                }
    return {"goalies": goalies, "skaters": skaters}


def _box_is_current(box):
    """True if a saved boxscore has every field _box_row() writes today. One
    saved by an older version (e.g. before goalie goals_against was kept)
    is fetched again rather than kept, so a new field reaches every game."""
    return all("goals_against" in g
               for side in box.get("goalies", {}).values() for g in side.get("all", []))


def _check_games(games, previous):
    """Raise DatasetError if the built dataset doesn't add up."""
    problems = []
    regular = {}
    for gid, g in games.items():
        if not g["date"] or g["away"] not in TEAMS or g["home"] not in TEAMS:
            problems.append(f"game {gid}: bad date or team ({g['date']}, {g['away']} @ {g['home']})")
        if g["game_type"] == settings.REGULAR_SEASON:
            for team in (g["away"], g["home"]):
                regular[team] = regular.get(team, 0) + 1
        if g["state"] in FINAL_STATES:
            if g["away_score"] is None or g["home_score"] is None:
                problems.append(f"game {gid}: finished but has no score")
            box = g["box"]
            if not box:
                problems.append(f"game {gid}: finished but has no boxscore")
            else:
                for side in ("away", "home"):
                    if not box["goalies"][side]["starter_id"]:
                        problems.append(f"game {gid}: no starting goalie for {side}")
                for team in (g["away"], g["home"]):
                    if not any(p["team"] == team for p in box["skaters"].values()):
                        problems.append(f"game {gid}: boxscore has no skaters for {team}")
    for team in TEAMS:
        if regular.get(team, 0) != settings.REGULAR_SEASON_GAMES:
            problems.append(f"{team}: {regular.get(team, 0)} regular-season games, "
                            f"expected {settings.REGULAR_SEASON_GAMES}")
    vanished = [gid for gid, g in previous.items() if g.get("box") and gid not in games]
    if vanished:
        problems.append(f"{len(vanished)} game(s) with a saved boxscore are no longer in "
                        f"the schedule: {', '.join(vanished[:10])}")
    if problems:
        raise DatasetError(f"games failed {len(problems)} check(s): " + "; ".join(problems[:20]))


def fetch_games(today):
    """Strict: raises DatasetError on any error; saves only a complete, checked file."""
    season = settings.SEASON
    schedules = {}
    for i, team in enumerate(TEAMS):
        if i:
            time.sleep(settings.NHL_REQUEST_GAP_SECONDS)
        result = nhl_club_schedule.fetch_club_schedule(team, season)
        if not result.ok:
            raise DatasetError(f"club schedule for {team} failed: {result.error}", [result])
        schedules[team] = result.data

    previous = _previous_data("games")
    games = {}
    for team_games in schedules.values():
        for g in team_games:
            row = _game_row(g)
            gid = str(row["game_id"])
            old = previous.get(gid)
            if old and old.get("box") and _box_is_current(old["box"]):
                row["box"] = old["box"]            # boxscores are fetched once, then kept
            games[gid] = row

    need_box = [gid for gid, g in sorted(games.items())
                if g["state"] in FINAL_STATES and not g["box"]]
    print(f"  {len(games)} games; {len(need_box)} finished game(s) need a boxscore")
    for i, gid in enumerate(need_box):
        if i:
            time.sleep(settings.NHL_REQUEST_GAP_SECONDS)
        result = nhl_boxscore.fetch_boxscore(int(gid))
        if not result.ok:
            raise DatasetError(f"boxscore for game {gid} failed: {result.error}", [result])
        games[gid]["box"] = _box_row(result.data)

    _check_games(games, previous)

    summary = transport.FetchResult(True, "nhl", "club-schedule-season + boxscore", data=games)
    raw_store.save("games", summary, for_date=today, params={"season": season}, meta={
        "season": season,
        "games": len(games),
        "finished": sum(1 for g in games.values() if g["state"] in FINAL_STATES),
        "boxscores_added": len(need_box),
    })
    return True


# --- live_scores ------------------------------------------------------------------

def fetch_live_scores(today):
    result = nhl_scores.fetch_scores(today)
    if result.ok:
        result.data = {
            str(g["id"]): {
                **{k: v for k, v in nhl_scores.summary(g).items() if k != "game_id"},
                "period_type": (g.get("periodDescriptor") or {}).get("periodType"),   # REG / OT / SO
                "clock": (g.get("clock") or {}).get("timeRemaining"),
                "in_intermission": (g.get("clock") or {}).get("inIntermission"),
            }
            for g in result.data
        }
    return raw_store.save("live_scores", result, for_date=today, params={"date": today})


# --- rosters ----------------------------------------------------------------------

def fetch_rosters(today):
    """Strict: raises DatasetError on any failed team or failed check."""
    data = {}
    for i, team in enumerate(TEAMS):
        if i:
            time.sleep(settings.NHL_REQUEST_GAP_SECONDS)
        result = nhl_roster.fetch_current_roster(team)
        if not result.ok:
            raise DatasetError(f"roster for {team} failed: {result.error}", [result])
        data[team] = {str(pid): {**p, "name": f"{p['first_name']} {p['last_name']}".strip()}
                      for pid, p in result.data.items()}

    problems = []
    for team, players in data.items():
        goalies = sum(1 for p in players.values() if p["group"] == "goalies")
        if len(players) < MIN_ROSTER_PLAYERS:
            problems.append(f"{team}: only {len(players)} players (minimum {MIN_ROSTER_PLAYERS})")
        if goalies < MIN_ROSTER_GOALIES:
            problems.append(f"{team}: no goalies")
        unnamed = [pid for pid, p in players.items() if not p["name"]]
        if unnamed:
            problems.append(f"{team}: {len(unnamed)} player(s) without a name")
    if problems:
        raise DatasetError(f"rosters failed {len(problems)} check(s): " + "; ".join(problems[:20]))

    summary = transport.FetchResult(True, "nhl", "roster/{team}/current", data=data)
    raw_store.save("rosters", summary, for_date=today, meta={
        "players": sum(len(p) for p in data.values()),
    })
    return True


# --- player_stats -----------------------------------------------------------------

SKATER_FIELDS = ("playerId", "skaterFullName", "teamAbbrevs", "positionCode", "gamesPlayed",
                 "goals", "assists", "points", "shots", "timeOnIcePerGame", "blockedShots")
GOALIE_FIELDS = ("playerId", "goalieFullName", "teamAbbrevs", "gamesPlayed", "gamesStarted",
                 "wins", "savePct", "goalsAgainstAverage")


def _season_stats(season):
    """{"skaters": {pid: {...}}, "goalies": {pid: {...}}} for one season.
    Skater summary and realtime are merged by playerId. Raises DatasetError."""
    reports = {}
    for entity, report in (("skater", "summary"), ("skater", "realtime"), ("goalie", "summary")):
        result = nhl_stats.fetch_report(entity, report, season)
        if not result.ok:
            raise DatasetError(f"{entity}/{report} for {season} failed: {result.error}", [result])
        reports[(entity, report)] = result.data

    summary, realtime = reports[("skater", "summary")], reports[("skater", "realtime")]
    goalie_rows = reports[("goalie", "summary")]
    problems = []
    if not summary or not goalie_rows:
        problems.append(f"{season}: no skaters or no goalies returned")
    if {r["playerId"] for r in summary} != {r["playerId"] for r in realtime}:
        problems.append(f"{season}: skater summary ({len(summary)}) and realtime ({len(realtime)}) "
                        f"list different players")
    skaters = {str(r["playerId"]): dict(r) for r in summary}
    for r in realtime:
        skaters.setdefault(str(r["playerId"]), {}).update(r)
    goalies = {str(r["playerId"]): r for r in goalie_rows}
    for label, rows, fields in (("skater", skaters, SKATER_FIELDS), ("goalie", goalies, GOALIE_FIELDS)):
        missing = sorted({f for row in rows.values() for f in fields if f not in row})
        if missing:
            problems.append(f"{season}: {label} rows missing field(s) {missing}")
    if problems:
        raise DatasetError("player_stats failed check(s): " + "; ".join(problems))
    return {"skaters": skaters, "goalies": goalies}


def fetch_player_stats(today):
    """Strict: raises DatasetError on any failed call or failed check."""
    previous = _previous_data("player_stats")
    seasons, fetched = {}, []
    for season in [settings.SEASON] + settings.PRIOR_SEASONS:
        if season != settings.SEASON and season in previous:
            seasons[season] = previous[season]     # past seasons never change
            continue
        seasons[season] = _season_stats(season)
        fetched.append(season)
    summary = transport.FetchResult(True, "nhl_stats", "skater/summary + skater/realtime + goalie/summary",
                                    data=seasons)
    raw_store.save("player_stats", summary, for_date=today, meta={
        "current_season": settings.SEASON,
        "seasons_fetched_this_run": fetched,
        "counts": {s: {"skaters": len(v["skaters"]), "goalies": len(v["goalies"])}
                   for s, v in seasons.items()},
    })
    return True


# --- team_stats -------------------------------------------------------------------

TEAM_FIELDS = ("gamesPlayed", "goalsForPerGame", "goalsAgainstPerGame",
               "powerPlayPct", "penaltyKillPct")


def fetch_team_stats(today):
    """Strict: raises DatasetError on a failed call or failed check."""
    result = nhl_stats.fetch_report("team", "summary", settings.SEASON)
    if not result.ok:
        raise DatasetError(f"team/summary failed: {result.error}", [result])
    by_name = {name: abbrev for abbrev, name in FULL_NAMES.items()}
    problems = []
    unmapped = [r.get("teamFullName") for r in result.data if r.get("teamFullName") not in by_name]
    if unmapped:
        problems.append(f"team name(s) not in names.FULL_NAMES: {unmapped}")
    data = {by_name[r["teamFullName"]]: r for r in result.data if r.get("teamFullName") in by_name}
    missing_teams = sorted(set(TEAMS) - set(data))
    if missing_teams:
        problems.append(f"missing team(s): {', '.join(missing_teams)}")
    for team, row in data.items():
        absent = [f for f in TEAM_FIELDS if row.get(f) is None]
        if absent:
            problems.append(f"{team}: missing {absent}")
    if problems:
        raise DatasetError("team_stats failed check(s): " + "; ".join(problems), [result])
    result.data = data
    raw_store.save("team_stats", result, for_date=today, params={"season": settings.SEASON})
    return True


# --- injuries ---------------------------------------------------------------------

def _in_season(today):
    return settings.SEASON_START <= today <= settings.SEASON_END


def fetch_injuries(today):
    """Strict: raises DatasetError on a failed call or failed check.
    (api_fetch.injuries already fails on an unexpected ESPN reply or an
    unknown team code.) Zero injuries league-wide is an error in season."""
    result = injuries.fetch_injuries()
    if not result.ok:
        raise DatasetError(f"ESPN injuries failed: {result.error}", [result])
    problems = []
    if not result.data and _in_season(today):
        problems.append("ESPN listed zero injuries league-wide during the season")
    incomplete = sum(1 for p in result.data if not p.player or not p.status)
    if incomplete:
        problems.append(f"{incomplete} entry(ies) without a name or status")
    if problems:
        raise DatasetError("injuries failed check(s): " + "; ".join(problems), [result])
    raw_store.save("injuries", result, for_date=today)
    return True


# --- odds (not strict) ------------------------------------------------------------
# A failed odds dataset keeps its previous file and the run continues (no
# 10-minute retry), but every error goes to the error log.

def _odds_key():
    return settings.secret("ODDS_API_KEY")


def _credit_check(result, label):
    usage = odds_h2h.usage(result)
    remaining = usage.get("requests_remaining")
    print(f"  Odds API credits remaining after {label}: {remaining}")
    if remaining is not None and remaining < settings.ODDS_CREDITS_ALERT_BELOW:
        msg = (f"Odds API credits low: {remaining} left "
               f"(alert below {settings.ODDS_CREDITS_ALERT_BELOW}), after {label}.")
        print(f"::warning::{msg}")
        # Finding #21: a ::warning:: in the log is not a notification. Email the
        # same way the pipeline's other alerts go out (monitor.send_alert ->
        # Brevo, to GRINDLINE_ALERT_TO). Imported lazily and guarded so a
        # missing key or a send error can never fail the fetch - low credit is
        # a heads-up, not a reason to abort today's data. send_alert itself
        # no-ops without a key and never raises.
        try:
            import monitor
            monitor.send_alert("Grindline: Odds API credits low", msg)
        except Exception as e:                       # noqa: BLE001
            print(f"  [credit alert skipped: {type(e).__name__}: {e}]")
    return usage


def fetch_odds_h2h(today):
    """Moneylines for every upcoming game, every book, in ONE call. Readers
    filter to the books they show (odds_h2h.only_books)."""
    result = odds_h2h.fetch_h2h(_odds_key(), bookmakers=None)
    meta = {}
    if result.ok:
        meta = {"usage": _credit_check(result, "odds_h2h"),
                "events": len(result.data),
                "books": sorted({b["key"] for e in result.data for b in e.get("bookmakers", [])})}
    return raw_store.save("odds_h2h", result, for_date=today, meta=meta,
                          params={"regions": settings.ODDS_REGIONS, "markets": "h2h"})


def fetch_odds_props(today):
    """Player props for tonight's games: 1 events call, then one call per
    game per market in settings.PROP_MARKETS. A market the API doesn't offer
    for a game (400/404/422) is noted, not an error. Any other failed call is
    logged and the rest is still saved."""
    key = _odds_key()
    events = odds_props.fetch_events(key)
    if not events.ok:
        return raw_store.save("odds_props", events, for_date=today)   # logs the error
    tonight = odds_props.events_on(events.data, today)
    print(f"  {len(events.data)} upcoming event(s), {len(tonight)} tonight")

    data, unavailable, failures, last_ok = {}, [], [], None
    for ev in tonight:
        game = f"{ev.get('away_team')} @ {ev.get('home_team')}"
        props = []
        for market in settings.PROP_MARKETS:
            r = odds_props.fetch_event_market(key, ev["id"], market)
            if r.ok:
                props.extend(odds_props.outcomes(r.data, market))
                last_ok = r
            elif odds_props.is_unavailable(r):
                unavailable.append({"event_id": ev["id"], "game": game, "market": market,
                                    "status_code": r.status_code})
            else:
                failures.append(r)
        data[ev["id"]] = {"game": game, "away_team": ev.get("away_team"),
                          "home_team": ev.get("home_team"),
                          "commence_time": ev.get("commence_time"), "props": props}

    calls = len(tonight) * len(settings.PROP_MARKETS)
    if tonight and len(failures) == calls:
        return raw_store.save("odds_props", failures[0], for_date=today)   # every call failed: logs it
    meta = {"markets": list(settings.PROP_MARKETS), "events_tonight": len(tonight),
            "props": sum(len(v["props"]) for v in data.values()),
            "unavailable": unavailable, "failed_calls": len(failures)}
    if last_ok is not None:
        meta["usage"] = _credit_check(last_ok, "odds_props")
    summary = transport.FetchResult(True, "odds_api", odds_props.EVENT_ODDS_URL, data=data)
    raw_store.save("odds_props", summary, for_date=today, meta=meta,
                   params={"regions": settings.ODDS_REGIONS, "markets": list(settings.PROP_MARKETS)})
    if failures:
        raw_store.log_error("odds_props", f"{len(failures)} of {calls} prop market call(s) failed; "
                            f"the rest was saved", failures, mark_failed=False)
        print(f"::warning::odds_props: {len(failures)} of {calls} market call(s) failed - logged, rest saved")
    return True


DATASETS = {
    "games": fetch_games,
    "live_scores": fetch_live_scores,
    "rosters": fetch_rosters,
    "player_stats": fetch_player_stats,
    "team_stats": fetch_team_stats,
    "injuries": fetch_injuries,
    "odds_h2h": fetch_odds_h2h,
    "odds_props": fetch_odds_props,
}


# A strict dataset that fails is tried once more after this pause; each
# attempt already retries its own calls (api_fetch.transport). live_scores
# isn't retried: its job runs every 15 minutes anyway.
DATASET_ATTEMPTS = 2
DATASET_RETRY_DELAY_SECONDS = settings.DATASET_RETRY_DELAY_SECONDS


def _run_with_retry(name, today):
    """Build one dataset; True if saved. Every failed attempt goes to the
    error log, with "attempt N of M" in the reason."""
    attempts = DATASET_ATTEMPTS if name in CRITICAL else 1
    for attempt in range(1, attempts + 1):
        try:
            if DATASETS[name](today):
                if attempt > 1:
                    print(f"  {name}: succeeded on attempt {attempt}")
                return True
            reason = f"fetch failed (details in {raw_store.ERROR_LOG_PATH})"   # already logged by raw_store.save
        except DatasetError as e:
            reason = e.reason
            raw_store.log_error(name, f"attempt {attempt} of {attempts}: {e.reason}", e.failures)
        if attempt < attempts:
            print(f"::warning::{name} failed (attempt {attempt} of {attempts}): {reason}")
            print(f"  Retrying {name} in {DATASET_RETRY_DELAY_SECONDS / 60:g} min...")
            time.sleep(DATASET_RETRY_DELAY_SECONDS)
        else:
            print(f"  {name} failed (attempt {attempt} of {attempts}): {reason}")
    return False


def main():
    today = raw_store.site_today()
    wanted = sys.argv[1:] or list(DATASETS)
    unknown = [n for n in wanted if n not in DATASETS]
    if unknown:
        raise SystemExit(f"Unknown dataset(s): {', '.join(unknown)}. Known: {', '.join(DATASETS)}")
    failed = []
    for name in wanted:
        started = time.time()
        print(f"Fetching {name} for {today}...")
        ok = _run_with_retry(name, today)
        if not ok and name in CRITICAL:
            print(f"::error::fetch_data: {name} FAILED after {DATASET_ATTEMPTS} attempts")
            print(f"Stopping the run: nothing saved for {name}, remaining datasets not fetched. "
                  f"Details in {raw_store.ERROR_LOG_PATH}")
            sys.exit(1)
        print(f"  {name}: {'saved' if ok else 'FAILED - previous file kept'} "
              f"({time.time() - started:.0f}s)")
        if not ok:
            failed.append(name)
    if failed:
        print(f"::error::fetch_data: {len(failed)} dataset(s) failed: {', '.join(failed)} "
              f"- previous files kept, see {raw_store.MANIFEST_PATH}")
        sys.exit(1)
    print("All datasets saved.")


if __name__ == "__main__":
    main()
