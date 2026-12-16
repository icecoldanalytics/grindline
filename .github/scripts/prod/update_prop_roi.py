#!/usr/bin/env python3
"""
Grades every logged player prop pick in data/prop_log.json against real
NHL box scores, then computes n / hit rate / ROI / 95% CI - overall and
per market - and writes data/prop_roi.json.

This is the props equivalent of update_roi.py: capture_signals.py logs
picks as they're made (data/signal_log.json), update_roi.py grades and
reports on them once results are known. Here, update_fantasy.py's
log_props() logs picks as they're made (data/prop_log.json, following
the same pattern), and this script does the grading and reporting -
run it after update_fantasy.py, once games have had time to finish.

Not named backtest_prop_*.py on purpose, despite computing backtest-style
stats: backtest_prop_model.py / backtest_prop_model_full.py are one-off
historical reconstructions of generate_real_props.py's edge-model
algorithm against every historical game. This script grades actual
logged picks incrementally as they resolve, the same ongoing role
update_roi.py plays for Rest Edge - re-running this file name would
invite exactly the producer/consumer confusion this script's own
sibling task was written to catch.

Grading source: the final scores and boxscores saved in data/raw/games.json
(fetched by fetch_data.py) - no API call. games.json must be for today and
less than MAX_AGE_HOURS old, otherwise the script stops before writing.
Player stats are matched by (first initial, last name), accents ignored,
since the boxscore has abbreviated names ("M. Domi", "A. Lafrenière")
against the log's full names ("Max Domi", "Alexis Lafreniere") - same
matching approach grade_prop_picks.py already uses successfully for the
older (now superseded) player_props_log.json.

Void: when the game is final and the player is not in its boxscore at all
(no skater with that last name - he didn't play), the prop is marked
void, as books refund it: left out of hit rate and ROI and counted under
"void" in prop_roi.json, not "pending". If the last name is there but the
first initial differs, it is a name mismatch, not a DNP: it stays pending
and is printed for review.

Market -> stat mapping:
  player_shots_on_goal -> shots on goal, Over/Under vs. line
  player_points        -> points, Over/Under vs. line
  player_assists       -> assists, Over/Under vs. line
  player_goal_scorer_anytime -> goals >= 1, side is "Yes" (no line)

ROI/CI method matches backtest_rest_signals.py: dollar-weighted ROI
across picks; 95% CI from the per-bet (pnl/risk*100) return distribution
(mean +/- 1.96 * SE). A win pays the posted American price; a loss costs
the stake - same math as calc_bucket() elsewhere in this repo, just
keyed to hit/miss instead of home_won.

Run:  python .github/scripts/prod/update_prop_roi.py
"""
import json
import math
import os
import statistics
from collections import defaultdict

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
from io_utils import atomic_write_json
# Finding #1: shared name keys. This script needs the "loose" key (drops
# apostrophes and dots) for matching the NHL boxscore API; imported under the
# local name normalize_name so the call sites below are unchanged.
# NAME_MAP + odds_contains are the shared abbrev->city needle map and matcher
# (the same pair capture_signals/update_dashboard/update_ticker use); they
# replace this file's own TEAM_ABBREV_SEARCH copy of the identical dict.
from names import normalize_name_loose as normalize_name, NAME_MAP, odds_contains

LOG_PATH = settings.data_path("prop_log")
OUTPUT_PATH = settings.data_path("prop_roi")
MAX_AGE_HOURS = settings.MAX_AGE_HOURS_DAILY
FINAL_STATES = ("OFF", "FINAL")
GAMES = {}        # games.json data, loaded once in main()

MIN_SAMPLE = 20


def load_json_or_fail(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        raise SystemExit(
            f"\n{path} exists but will not parse as JSON ({e}). Refusing to "
            f"continue - check {path}.bak before rerunning."
        )


def name_key(name):
    """(first_initial, last_name) - matches boxscore's abbreviated names
    ("M. Domi") against the log's full names ("Max Domi")."""
    clean = normalize_name(name)
    parts = clean.split()
    if not parts:
        return ("", "")
    return (parts[0][0], parts[-1])


def team_abbrev(full_name):
    """"Los Angeles Kings" -> "LAK". None (never a guessed wrong answer) if no
    known team's city/region substring is found in it. Matches by city/region
    substring, not an exact dict lookup - a full-name dict would need to track
    every Odds API naming quirk ("Utah Hockey Club" vs "Utah Mammoth",
    punctuation) exactly; substring containment against a city name doesn't
    care. Accents and periods are ignored on both sides (names.odds_contains):
    the Odds API writes "Montréal Canadiens" and "St Louis Blues", which never
    matched "montreal" / "st. louis" - every prop from those games stayed
    pending forever. Returns the FIRST matching needle in NAME_MAP order, so
    "New York Rangers" resolves to NYR (listed before NYI), as before."""
    for abbrev, needle in NAME_MAP.items():
        if odds_contains(needle, full_name):
            return abbrev.upper()
    return None


def find_game(date_str, away, home):
    """Returns (game, reason). game is set only once it is final with its
    boxscore saved; reason explains every other case so "team name didn't
    match anything" doesn't look identical to "game just hasn't finished
    yet"."""
    for g in GAMES.values():
        if (g["date"], g["away"], g["home"]) == (date_str, away, home):
            if g["state"] not in FINAL_STATES:
                return None, f"game found but not final yet (state={g['state']})"
            if not g.get("box"):
                return None, "game final but no boxscore saved in games.json"
            return g, None
    return None, f"no game on {date_str} had both {away} and {home} in games.json"


def get_boxscore_stats(game):
    """{(first_initial, last_name): {goals, assists, points, shots}} for the
    game's skaters (forwards + defense, as the boxscore lists them)."""
    stats = {}
    for p in game["box"]["skaters"].values():
        if not p.get("name"):
            continue
        stats[name_key(p["name"])] = {"goals": p["goals"], "assists": p["assists"],
                                      "points": p["points"], "shots": p["shots"]}
    return stats


MARKET_STAT = {
    "player_shots_on_goal": "shots",
    "player_points": "points",
    "player_assists": "assists",
}


def grade_one(entry, player_stats):
    market = entry["market"]
    side = (entry.get("side") or "").strip().lower()

    if market == "player_goal_scorer_anytime":
        actual = player_stats.get("goals")
        if actual is None:
            return None, None
        hit = actual >= 1 if side == "yes" else actual == 0
        return actual, hit

    stat_key = MARKET_STAT.get(market)
    if stat_key is None:
        return None, None
    actual = player_stats.get(stat_key)
    line = entry.get("line")
    if actual is None or line is None:
        return None, None
    line = float(line)
    if side == "over":
        hit = actual > line
    elif side == "under":
        hit = actual < line
    else:
        return None, None
    return actual, hit


def parse_odds_profit(price_str):
    val = float(str(price_str).replace("+", ""))
    if val > 0:
        return val, 100
    return 100, abs(val)


def calc_bucket(entries):
    n = len(entries)
    if n == 0:
        return {"n": 0, "wins": 0, "hit_rate": None, "roi": None, "roi_ci95": [None, None]}
    wins = sum(1 for e in entries if e["hit"])
    total_profit, total_risk, per_bet = 0.0, 0.0, []
    for e in entries:
        profit_if_win, risk = parse_odds_profit(e["price"])
        pnl = profit_if_win if e["hit"] else -risk
        total_profit += pnl
        total_risk += risk
        per_bet.append(pnl / risk * 100)
    roi = total_profit / total_risk * 100
    if n > 1:
        se = statistics.stdev(per_bet) / math.sqrt(n)
        mean_ret = statistics.mean(per_bet)
        ci = [round(mean_ret - 1.96 * se, 1), round(mean_ret + 1.96 * se, 1)]
    else:
        ci = [None, None]
    return {
        "n": n, "wins": wins, "hit_rate": round(wins / n * 100, 1),
        "roi": round(roi, 1), "roi_ci95": ci, "sample_ok": n >= MIN_SAMPLE,
    }


def fmt(label, r):
    if r["n"] == 0:
        print(f"  {label:<24} n=0")
        return
    ci = r["roi_ci95"]
    ci_str = f"[{ci[0]:+.1f}%, {ci[1]:+.1f}%]" if ci[0] is not None else "n/a"
    print(f"  {label:<24} n={r['n']:<5} wins={r['wins']:<5} hit_rate={r['hit_rate']:>5.1f}%  "
          f"roi={r['roi']:+.1f}%  95% CI={ci_str}")


def main():
    global GAMES
    today = raw_store.site_today()
    GAMES = raw_store.load_or_abort(   # before anything is graded or written
        "games", today,
        keeping=f"Nothing written ({LOG_PATH}, {OUTPUT_PATH} kept as they were).")
    if not os.path.exists(LOG_PATH):
        # Not an error: this is the normal state until update_fantasy.py has
        # logged its first real props (e.g. before the season starts, or on
        # any night no props were generated). Exit cleanly so a scheduled
        # workflow step doesn't fail daily on an expected, non-error state.
        print(f"{LOG_PATH} not found - nothing logged yet. Skipping.")
        return
    log = load_json_or_fail(LOG_PATH)

    pending = [e for e in log["entries"] if not e.get("graded")]
    if pending:
        print(f"Grading {len(pending)} pending props...")
        by_game = defaultdict(list)
        skipped_count = 0
        for e in pending:
            game = e.get("game") or ""
            if "@" not in game:
                print(f"  SKIP {e.get('player')} ({e.get('date')}): malformed game field {game!r} - no '@' separator")
                skipped_count += 1
                continue
            away_full, home_full = [t.strip() for t in game.split("@", 1)]
            away, home = team_abbrev(away_full), team_abbrev(home_full)
            if away is None or home is None:
                unmatched = away_full if away is None else home_full
                print(f"  SKIP {e.get('player')} ({e.get('date')}): couldn't map team name "
                      f"{unmatched!r} to an NHL abbreviation - update names.NAME_MAP")
                skipped_count += 1
                continue
            by_game[(e["date"], away, home)].append(e)

        graded_count = void_count = 0
        for i, ((date_str, away, home), entries) in enumerate(by_game.items()):
            game, reason = find_game(date_str, away, home)
            if game is None:
                print(f"  SKIP {len(entries)} prop(s) for {away}@{home} ({date_str}): {reason}")
                skipped_count += len(entries)
                continue
            stats = get_boxscore_stats(game)
            last_names = {k[1] for k in stats}
            for e in entries:
                player_stats = stats.get(name_key(e["player"]))
                if player_stats is None and name_key(e["player"])[1] not in last_names:
                    # Final game, nobody with that last name played: DNP.
                    print(f"  VOID {e['player']} ({date_str}): not in the final boxscore of "
                          f"{away}@{home} - didn't play, bet refunded")
                    e["graded"], e["void"], e["actual_stat"], e["hit"] = True, True, None, None
                    void_count += 1
                    continue
                if player_stats is None:
                    print(f"  SKIP {e['player']} ({date_str}): no boxscore match for this name "
                          f"(game {away}@{home}) - same last name, different first initial; "
                          f"check spelling against the boxscore's own name")
                    skipped_count += 1
                    continue
                actual, hit = grade_one(e, player_stats)
                if hit is None:
                    print(f"  SKIP {e['player']} ({date_str}): couldn't grade {e['market']} "
                          f"side={e.get('side')!r} line={e.get('line')!r} against stats {player_stats} "
                          f"- unknown market, missing line, or unrecognized side")
                    skipped_count += 1
                    continue
                e["actual_stat"] = actual
                e["hit"] = hit
                e["graded"] = True
                graded_count += 1
            if (i + 1) % 20 == 0:
                print(f"  ...{i + 1}/{len(by_game)} games")

        atomic_write_json(LOG_PATH, log)
        print(f"  Graded {graded_count} new props, voided {void_count}, "
              f"skipped {skipped_count} (reasons above).\n")
    else:
        print("Nothing pending to grade.\n")

    graded = [e for e in log["entries"] if e.get("graded") and not e.get("void")]
    voided = [e for e in log["entries"] if e.get("void")]
    overall = calc_bucket(graded)

    by_market = {}
    for market in sorted({e["market"] for e in graded}):
        by_market[market] = calc_bucket([e for e in graded if e["market"] == market])

    output = {
        "total_logged": len(log["entries"]),
        "total_graded": len(graded),
        "void": len(voided),
        "pending": len(log["entries"]) - len(graded) - len(voided),
        "overall": overall,
        "by_market": by_market,
    }
    atomic_write_json(OUTPUT_PATH, output)

    print("=" * 66)
    print("PROP PICK PERFORMANCE")
    print("=" * 66)
    fmt("OVERALL", overall)
    print()
    for market, r in by_market.items():
        fmt(market, r)
    print(f"\n✓ Wrote {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
