"""Rest-edge odds-math + signal-predicate tests (Finding #57).

Covers rest_edge.py: the American-odds conversions, profit/breakeven, the
home-ML average, and the three signal predicates that decide whether a game
is a Rest Edge / Emerging Edge / Cancelled signal. These drive both the live
capture and the ROI grading, so a regression here silently changes what the
product bets and what it reports.
"""
import math

import pytest

import rest_edge as re


# ── american_to_prob ────────────────────────────────────────────────────────
def test_american_to_prob_negative():
    assert re.american_to_prob(-130) == pytest.approx(0.5652174, abs=1e-6)


def test_american_to_prob_positive():
    assert re.american_to_prob(120) == pytest.approx(0.4545455, abs=1e-6)


def test_american_to_prob_even_money():
    assert re.american_to_prob(100) == pytest.approx(0.5, abs=1e-9)
    assert re.american_to_prob(-100) == pytest.approx(0.5, abs=1e-9)


# ── prob_to_american (inverse of the above) ─────────────────────────────────
def test_prob_to_american_even_and_favorite():
    assert re.prob_to_american(0.5) == pytest.approx(100.0, abs=1e-6)
    assert re.prob_to_american(0.6) == pytest.approx(-150.0, abs=1e-6)


def test_prob_american_roundtrip():
    for odds in (-200, -130, -110, 100, 120, 250):
        p = re.american_to_prob(odds)
        assert re.prob_to_american(p) == pytest.approx(float(odds), abs=1e-4)


# ── profit (per 1u stake) ────────────────────────────────────────────────────
def test_profit_winning_bets():
    # -110 winner returns 100/110 units of profit
    assert re.profit(-110, True) == pytest.approx(90.909091, abs=1e-6)
    # +150 winner returns 1.5 units (150 on a 100 stake)
    assert re.profit(150, True) == pytest.approx(150.0, abs=1e-6)


def test_profit_losing_bet_is_minus_stake():
    assert re.profit(150, False) == pytest.approx(-100.0, abs=1e-6)
    assert re.profit(-110, False) == pytest.approx(-100.0, abs=1e-6)


# ── breakeven ────────────────────────────────────────────────────────────────
def test_breakeven_is_implied_prob_percent():
    # -110 breakeven ~ 52.38%
    assert re.breakeven(-110) == pytest.approx(52.380952, abs=1e-5)


# ── home_ml_average (averages in prob space, ignores |price| < 100) ──────────
def _books(*prices):
    """Build minimal bookmaker records with a home-team ML outcome each."""
    return [
        {
            "markets": [
                {"key": "h2h", "outcomes": [{"name": "Detroit Red Wings", "price": p}]}
            ]
        }
        for p in prices
    ]


def test_home_ml_average_blends_two_prices():
    # -130 and -110 average, back to American, ~ -119.5
    books = _books(-130, -110)
    assert re.home_ml_average(books, "Detroit Red Wings") == pytest.approx(-119.5, abs=0.5)


def test_home_ml_average_none_when_no_book_prices_home():
    assert re.home_ml_average([], "Detroit Red Wings") is None


# ── signal predicates (the heart of the product) ─────────────────────────────
def test_is_rest_edge_only_away1_home2():
    assert re.is_rest_edge(1, 2) is True
    assert re.is_rest_edge(1, 3) is False
    assert re.is_rest_edge(2, 2) is False
    assert re.is_rest_edge(1, None) is False


def test_is_emerging_edge_away1_home_ge2():
    assert re.is_emerging_edge(1, 2) is True
    assert re.is_emerging_edge(1, 5) is True
    assert re.is_emerging_edge(1, 1) is False
    assert re.is_emerging_edge(2, 5) is False
    assert re.is_emerging_edge(1, None) is False


def test_is_cancelled_both_on_b2b():
    assert re.is_cancelled(1, 1) is True
    assert re.is_cancelled(1, 2) is False
    assert re.is_cancelled(2, 1) is False


def test_rest_edge_implies_emerging_edge():
    # Every Rest Edge is also an Emerging Edge (home>=2), but not vice-versa.
    assert re.is_rest_edge(1, 2) and re.is_emerging_edge(1, 2)
    assert re.is_emerging_edge(1, 4) and not re.is_rest_edge(1, 4)
