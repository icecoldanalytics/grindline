#!/usr/bin/env python3
"""
Single source of truth for the Rest Edge signal: away team on a
back-to-back, home team rested exactly two days -> back the home side.

Signal 1 (home rested 3+ days) backtested at -3.6% ROI / 57.6% win rate
across 311 games at real closing moneylines, pooled across all four
backfilled seasons (see backtest_rest_signals.py / data/rest_signal_backtest.json)
and has been retired - it is no longer computed or logged anywhere in the
live pipeline.

Every script that needs the rule itself, or the odds-to-profit math, should
import from here rather than re-deriving it. Each caller keeps its own
schedule-fetching (that legitimately differs by data source), and only
passes plain "days since last game" integers in here.
"""


def is_rest_edge(away_rest_days, home_rest_days):
    return away_rest_days == 1 and home_rest_days == 2


def is_emerging_edge(away_rest_days, home_rest_days):
    """Away team on a back-to-back, home team NOT on a back-to-back (any
    amount of rest, not just exactly 2 days the way is_rest_edge requires) -
    the broader population backtest_goalie_overlay_broad.py tested the
    goalie-identity overlay against (away started its #1 goalie vs a
    backup). A game satisfying is_rest_edge() also satisfies this - the
    two are deliberately not exclusive. They're different questions (the
    home team's own rest vs. which goalie the tired away team starts), so
    the same game can legitimately be logged under both."""
    return away_rest_days == 1 and home_rest_days is not None and home_rest_days >= 2


def is_cancelled(away_rest_days, home_rest_days):
    return away_rest_days == 1 and home_rest_days == 1


def american_to_prob(american):
    """American price -> implied win probability (0..1), vig included."""
    a = float(american)
    if a < 0:
        return -a / (-a + 100.0)
    return 100.0 / (a + 100.0)


def prob_to_american(prob):
    """Implied probability (0..1) -> American price. Never returns a value in
    the invalid (-100, +100) gap: p > 0.5 gives a negative price <= -100,
    p < 0.5 a positive price >= +100, p == 0.5 is exactly +100."""
    p = float(prob)
    if p <= 0.0 or p >= 1.0:
        raise ValueError(f"probability out of range: {prob}")
    if p > 0.5:
        return round(-(p / (1.0 - p)) * 100.0, 1)
    return round(((1.0 - p) / p) * 100.0, 1)


def home_ml_average(bookmakers, home_team):
    """Consensus American home moneyline across every book offering h2h in
    this snapshot (Finding #7).

    Books are averaged in IMPLIED-PROBABILITY space, not on the American
    numbers directly: averaging American prices is nonsense when books
    disagree on the favourite (e.g. +105 and -102 average to an impossible
    +1.5). Each price -> implied prob -> mean -> back to a valid American
    price, so the result is never stuck in the invalid (-100, +100) gap.
    Invalid book prices (|price| < 100, which no real moneyline uses) are
    dropped before averaging."""
    probs = []
    for bk in bookmakers:
        for mkt in bk.get("markets", []):
            if mkt.get("key") != "h2h":
                continue
            for out in mkt.get("outcomes", []):
                if out.get("name") == home_team:
                    price = out.get("price")
                    if price is None or abs(price) < 100:
                        continue  # not a valid moneyline; skip it
                    probs.append(american_to_prob(price))
    if not probs:
        return None
    return prob_to_american(sum(probs) / len(probs))


def profit(american, won):
    """Profit on a 100-unit stake at the given American price."""
    if not won:
        return -100.0
    return 100.0 * 100.0 / abs(american) if american < 0 else float(american)


def breakeven(american):
    """Win rate needed to break even at this price, as a percentage."""
    a = abs(american)
    return (a / (a + 100) * 100) if american < 0 else (100 / (american + 100) * 100)


def parse_odds_profit(american):
    """Returns (profit_if_win, risk) normalized to a $100-equivalent stake -
    the shape backtest_rest_signals.py's per-bet-return CI math wants."""
    if american > 0:
        return american, 100
    return 100, abs(american)
