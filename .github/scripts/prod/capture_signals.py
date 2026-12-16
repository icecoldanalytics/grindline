#!/usr/bin/env python3
"""
Capture today's signal games with the morning moneyline.

Makes no API call. Reads the files fetch_data.py saved:
  data/raw/games.json      - today's games and the last days' games (rest days)
  data/raw/odds_h2h.json   - moneylines, all books (the same call this script
                             used to make itself)
Both must be for today and less than MAX_AGE_HOURS old - otherwise nothing
is logged and the script exits 1 (a day's signals must not go missing from
the record quietly, nor be logged at an old price).

What matters is that the exact capture time IS recorded, honestly, per
game: price_source is stamped "live_HH:MM_MT" using the clock time (MT)
the odds were actually fetched (odds_h2h.json's fetched_at), so
update_roi.py (and the site) can show each game's true capture time.

Appends ungraded entries to data/signal_log.json (Rest Edge) and
data/emerging_edge_log.json (Emerging Edge - away B2B, home rested ANY
amount, not just exactly 2 days). Same odds snapshot serves both -
Emerging Edge is a strict superset of Rest Edge's home_rest==2 condition,
so a game can legitimately be logged in both files; this does not cost a
second Odds API credit. update_roi.py fills in final scores on its next
nightly run, and - for Emerging Edge only - resolves which bucket
(started its #1 goalie vs. a backup) each game belongs to once that
game's boxscore exists; capture_signals.py runs before puck drop and has
no way to know who's actually starting, so away_starter/goalie_bucket
are logged null here and filled in later.
"""

import json
import os
import sys
from datetime import datetime, timedelta

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
from api_fetch import odds_h2h
from io_utils import atomic_write_json
from names import FULL_NAMES, NAME_MAP, odds_contains
from rest_edge import home_ml_average, is_emerging_edge, is_rest_edge

LOG_PATH = settings.data_path("signal_log")
EMERGING_LOG_PATH = settings.data_path("emerging_edge_log")
# Finding #19: candidates we could not price (Odds API outage or empty quota)
# are recorded here instead of being dropped silently, so they can be
# backfilled later. This file is NEVER read by the grader (update_roi.py) -
# the signal logs still hold priced entries only, so grading math and the
# #4 stale-pending guard are untouched. A backfill tool moves a row from here
# into the right signal log once a real price for that date is obtained.
MISSED_PATH = settings.data_path("missed_candidates")
# Finding #38: one lookback value (settings.REST_LOOKBACK_DAYS), used both to
# BUILD the rest history and to SCAN it - previously LOOKBACK_DAYS=10 built the
# history while rest_days() scanned MAX_LOOKBACK=20, so a team returning from an
# 11-20 day break was never found and the game was silently skipped.
MAX_AGE_HOURS = settings.MAX_AGE_HOURS_DAILY
GAMES = {}        # games.json data, loaded once in main()

# Finding #64: the single source of truth for team identity is the shared
# `names` module - no local copy that could drift (the old local set still
# listed the retired ARI and a duplicate abbrev->city map). FULL_NAMES holds
# exactly the 32 current teams; NAME_MAP (abbrev -> city needle) + odds_contains
# drive the odds matching, the same accent/dot-tolerant pair update_dashboard
# and update_ticker already use.
NHL_TEAMS = set(FULL_NAMES)


def teams_on(date_str):
    """Every team with a REGULAR-SEASON game (gameType == 2) scheduled or
    played on this date - used both for rest-day counting AND for which
    games are eligible to be logged. Confirmed live that these two must
    use the SAME definition: backtest_rest_signals.py's published record
    (509 games, 62.1%, +5.6% ROI) is regular-season-only not by choice but
    because its underlying Odds API discovery data never contained a
    single preseason game across all four backfilled seasons (earliest
    commence_time in data/historical_h2h_events_cache.json is 2022-10-07,
    the actual season opener) - so "preseason counts toward rest" was
    never what got validated, regardless of what this script or the site
    copy claimed. Restricting to regular season here means rest naturally
    can't be computed - and the signal naturally can't fire - during
    preseason at all, since there's no current-season regular-season
    history yet to look back through; no separate check is needed once
    the season is underway either, since by then every game in the
    lookback window is already regular season.

    From games.json (the whole season's schedule, every game state) - it
    used to be one NHL score/{date} call per date, and a failed call gave
    an empty day here, which made a team that played look rested and could
    log a false signal."""
    teams, games = set(), []
    for g in sorted((g for g in GAMES.values() if g["date"] == date_str),
                    key=lambda g: (g["start_time_utc"] or "", g["game_id"])):
        if g["game_type"] != settings.REGULAR_SEASON:
            continue
        # Finding #37: a postponed/cancelled game is listed on its original
        # date like a normal game; it never happened, so it must not count
        # toward rest-day or B2B counting (nor be eligible to log a signal).
        if g.get("schedule_state") in settings.POSTPONED_SCHEDULE_STATES:
            continue
        away, home = g["away"], g["home"]
        # Finding #64: don't drop an unknown code in silence - a game vanishing
        # from rest/B2B counting because of a typo or a new/renamed franchise
        # should be visible in the run log, not invisible.
        unknown = [c for c in (away, home) if c not in NHL_TEAMS]
        if unknown:
            print(f"  [teams_on {date_str}] skipping game with unknown team code(s) "
                  f"{unknown}: {away} @ {home}")
            continue
        teams.add(away)
        teams.add(home)
        games.append({"away": away, "home": home})
    return teams, games


def rest_days(team, day, teams_by_date):
    """Days since this team's last regular-season game, scanning back over the
    REST_LOOKBACK_DAYS window.

    Finding #62: when no earlier game is found in the window - a season opener,
    or a team returning from a break longer than the window - treat the team as
    FULLY RESTED (REST_LOOKBACK_DAYS + 1) rather than returning None and having
    the game skipped. This matters for staggered season openers: the away team
    may already be on a back-to-back (played yesterday) while the home team is
    in its first game of the season, which is a legitimate Emerging Edge. The
    sentinel is far above 2, so it never looks like a back-to-back (away_rest
    must be exactly 1) and never fires a false signal for the rested side."""
    for back in range(1, settings.REST_LOOKBACK_DAYS + 1):
        prev = (day - timedelta(days=back)).strftime("%Y-%m-%d")
        if team in teams_by_date.get(prev, set()):
            return back
    return settings.REST_LOOKBACK_DAYS + 1


# Candidates we could not price are recorded for backfill (#19); the signal
# logs themselves are never touched on a failed input, so this names them as
# "kept" on abort.
LOAD_ABORT_KEEPING = f"Nothing logged ({LOG_PATH}, {EMERGING_LOG_PATH} kept as they were)."


def odds_capture_time(fetched_at):
    """odds_h2h.json's fetched_at (UTC ISO) as MT clock time - the moment
    the logged prices were actually live."""
    return datetime.fromisoformat(fetched_at.replace("Z", "+00:00")).astimezone(settings.SITE_TZ)


def find_event(events, away, home, game_date=None):
    """Finds the event by fuzzy city-name matching (live odds use full
    team names; our signal candidates use abbreviations).

    Finding #24: when game_date (Eastern YYYY-MM-DD) is given, an event is
    only matched if its own commence_time falls on that date - so a
    right-teams/wrong-date event (the same matchup on another night in a
    stale or multi-day snapshot) is never priced as tonight's game. An event
    whose commence_time is missing/unparseable is left eligible rather than
    silently dropped."""
    a = NAME_MAP.get(away.lower(), away.lower())
    h = NAME_MAP.get(home.lower(), home.lower())
    for e in events:
        teams = (e.get("home_team", ""), e.get("away_team", ""))
        if not (any(odds_contains(a, t) for t in teams) and any(odds_contains(h, t) for t in teams)):
            continue
        if game_date is not None:
            ed = odds_h2h.game_date_eastern(e)
            if ed is not None and ed != game_date:
                continue
        return e
    return None


def home_best_price(event):
    """Best (most favorable to a bettor) home price across bookmakers, for
    the home_ml_best field - the average itself comes from
    rest_edge.home_ml_average() using the event's exact home_team string."""
    prices = []
    home_team = event.get("home_team", "")
    for bk in event.get("bookmakers", []):
        for mkt in bk.get("markets", []):
            if mkt.get("key") != "h2h":
                continue
            for out in mkt.get("outcomes", []):
                if out.get("name") == home_team:
                    prices.append(out["price"])
    if not prices:
        return None
    return max(prices, key=lambda p: (100 * 100 / abs(p)) if p < 0 else p)


def home_book_prices(event):
    """Finding #56: each book's home moneyline at log time, {book_key: price},
    so the record keeps the full market behind the stored average/best - a
    1-book price can be told apart from a broad consensus, and avg/best stay
    recomputable later. Only valid moneylines (|price| >= 100, same filter
    home_ml_average uses) are kept. Last price wins if a book lists h2h twice
    (it shouldn't)."""
    home_team = event.get("home_team", "")
    out_prices = {}
    for bk in event.get("bookmakers", []):
        key = bk.get("key")
        if not key:
            continue
        for mkt in bk.get("markets", []):
            if mkt.get("key") != "h2h":
                continue
            for out in mkt.get("outcomes", []):
                if out.get("name") == home_team:
                    price = out.get("price")
                    if price is not None and abs(price) >= 100:
                        out_prices[key] = price
    return out_prices


def load_log(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {"schema": 1, "entries": []}


def log_candidates(path, candidates, signal_name, today_str, now, events, extra_fields=None):
    """Shared append logic for both signal_log.json and
    emerging_edge_log.json - same skip-if-already-logged, same price
    lookup against the one shared odds snapshot, same atomic write.

    Returns (added, missed): `missed` is the candidates that had no price
    (finding #19). They are NOT written to this priced log - the caller
    records them in missed_candidates.json and fails the run - so grading
    and the #4 stale-pending guard only ever see priced entries."""
    log = load_log(path)
    seen = {(e["date"], e["away"], e["home"]) for e in log["entries"]}

    added = 0
    missed = []
    for c in candidates:
        key = (today_str, c["away"], c["home"])
        if key in seen:
            print(f"    [{signal_name}] already logged: {c['away']} @ {c['home']}")
            continue

        event = find_event(events, c["away"], c["home"], game_date=today_str)
        avg = home_ml_average(event.get("bookmakers", []), event.get("home_team", "")) if event else None
        if avg is None:
            # Finding #19: record the candidate so it can be backfilled, rather
            # than dropping it silently. Kept out of the priced log on purpose.
            print(f"    [{signal_name}] NO PRICE for {c['away']} @ {c['home']} — recorded for backfill")
            missed.append({
                "date":   today_str,
                "away":   c["away"],
                "home":   c["home"],
                "home_rest": c["home_rest"],
                "signal": signal_name,
                "reason": "no_price",
                "recorded_at": f"live_{now.strftime('%H:%M')}_MT",
            })
            continue

        book_prices = home_book_prices(event)
        entry = {
            "date":         today_str,
            "away":         c["away"],
            "home":         c["home"],
            "away_rest":    1,
            "home_rest":    c["home_rest"],
            "signal":       signal_name,
            "home_ml_avg":  avg,
            "home_ml_best": home_best_price(event),
            # Finding #56: the full market behind the avg/best, so the record
            # is reproducible and a thin price is visible as such.
            "home_book_prices": book_prices,
            "n_books":      len(book_prices),
            "price_source": f"live_{now.strftime('%H:%M')}_MT",
            "graded":       False,
        }
        if extra_fields:
            entry.update(extra_fields)
        log["entries"].append(entry)
        added += 1
        print(f"    [{signal_name}] logged {c['away']} @ {c['home']} "
              f"(home rest {c['home_rest']}d) at {avg:+.1f}")

    if added:
        log["entries"].sort(key=lambda e: (e["date"], e["away"], e["home"]))
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        atomic_write_json(path, log)
        print(f"  ✓ Added {added} entries to {path}")
    else:
        print(f"  [{signal_name}] nothing new to add.")
    return added, missed


def log_missed(missed):
    """Record no-price candidates in missed_candidates.json (finding #19) so
    they survive an Odds API outage / empty quota and can be backfilled.
    Append-only, deduped by (date, away, home, signal); never read by the
    grader. Returns the number of NEW rows written."""
    log = load_log(MISSED_PATH)
    seen = {(e["date"], e["away"], e["home"], e["signal"]) for e in log["entries"]}
    new = 0
    for m in missed:
        key = (m["date"], m["away"], m["home"], m["signal"])
        if key in seen:
            continue
        seen.add(key)
        log["entries"].append(m)
        new += 1
    if new:
        log["entries"].sort(key=lambda e: (e["date"], e["signal"], e["away"], e["home"]))
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        atomic_write_json(MISSED_PATH, log)
        print(f"  ! Recorded {new} no-price candidate(s) in {MISSED_PATH} for backfill")
    return new


def main():
    global GAMES
    today = raw_store.site_now().date()
    today_str = today.strftime("%Y-%m-%d")
    print(f"Capturing signals for {today_str}...")
    GAMES = raw_store.load_or_abort("games", today_str, keeping=LOAD_ABORT_KEEPING, return_envelope=True)["data"]

    # Build rest history (same window rest_days() scans - finding #38)
    teams_by_date = {}
    for back in range(1, settings.REST_LOOKBACK_DAYS + 1):
        ds = (today - timedelta(days=back)).strftime("%Y-%m-%d")
        teams_by_date[ds], _ = teams_on(ds)

    _, todays_games = teams_on(today_str)
    if not todays_games:
        print("  No regular-season games today. Nothing to log.")
        return

    # Find candidates for both signals from the same rest computation.
    # Emerging Edge is a superset of Rest Edge (home_rest==2 satisfies
    # both) - a game can legitimately land in both candidate lists.
    rest_edge_candidates = []
    emerging_candidates = []
    for g in todays_games:
        away_rest = rest_days(g["away"], today, teams_by_date)
        home_rest = rest_days(g["home"], today, teams_by_date)
        # Finding #62: rest_days never returns None now - a team with no earlier
        # game is fully rested (REST_LOOKBACK_DAYS+1), so a staggered-opener home
        # team is eligible. The predicates below gate on the actual rest values.
        if is_rest_edge(away_rest, home_rest):
            rest_edge_candidates.append(dict(g, away_rest=1, home_rest=home_rest))
        if is_emerging_edge(away_rest, home_rest):
            emerging_candidates.append(dict(g, away_rest=1, home_rest=home_rest))

    print(f"  {len(todays_games)} games, {len(rest_edge_candidates)} Rest Edge candidates, "
          f"{len(emerging_candidates)} Emerging Edge candidates.")
    if not rest_edge_candidates and not emerging_candidates:
        return

    # Odds are only needed when there is something to log; then they must
    # be today's and fresh, or nothing is logged (exit 1).
    odds = raw_store.load_or_abort("odds_h2h", today_str, keeping=LOAD_ABORT_KEEPING, return_envelope=True)
    events = odds["data"]                  # all books, as the old live call returned
    now = odds_capture_time(odds["fetched_at"])

    _, missed_rest = log_candidates(LOG_PATH, rest_edge_candidates, "rest_edge", today_str, now, events)

    # Emerging Edge: away_starter/goalie_bucket start null - capture runs
    # before puck drop, so who's actually starting isn't knowable yet.
    # update_roi.py resolves these once each game's boxscore exists.
    _, missed_emerging = log_candidates(
        EMERGING_LOG_PATH, emerging_candidates, "emerging_edge", today_str, now, events,
        extra_fields={"away_starter": None, "goalie_bucket": None},
    )

    # Finding #19: a candidate with no price means an Odds API outage or empty
    # quota. Record every such candidate for backfill, then FAIL the run so the
    # outage is visible (a skipped candidate that never turns anything red is
    # exactly how signal games used to go missing for good).
    missed = missed_rest + missed_emerging
    if missed:
        log_missed(missed)
        lines = ", ".join(f"{m['signal']}:{m['away']}@{m['home']}" for m in missed)
        print(f"::error::capture_signals: {len(missed)} candidate(s) had NO price "
              f"(Odds API outage/empty quota?) — recorded in {MISSED_PATH} for backfill: {lines}")
        sys.exit(1)


if __name__ == "__main__":
    main()
