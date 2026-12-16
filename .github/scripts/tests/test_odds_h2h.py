"""Tests for odds_h2h.best_odds_for — the shared best-moneyline matcher.

This was duplicated in update_dashboard.py and update_ticker.py. It must pick
the BEST (most bettor-favorable) price per side across books plus the book
(#34), match teams accent/dot-tolerant via NAME_MAP + odds_contains, and skip
an event on another date when game_date is given (#24).
"""
from api_fetch import odds_h2h


def _event(home_team, away_team, prices, commence="2026-12-10T00:00:00Z"):
    """prices: list of (book_key, home_price, away_price)."""
    return {
        "home_team": home_team, "away_team": away_team, "commence_time": commence,
        "bookmakers": [
            {"key": bk, "markets": [{"key": "h2h", "outcomes": [
                {"name": home_team, "price": hp}, {"name": away_team, "price": ap}]}]}
            for bk, hp, ap in prices
        ],
    }


def test_picks_best_price_per_side_with_book():
    ev = _event("Vancouver Canucks", "Edmonton Oilers",
                [("fanduel", -130, 115), ("draftkings", -120, 125)])
    away_ml, home_ml, away_book, home_book = odds_h2h.best_odds_for("EDM", "VAN", [ev])
    # away: +125 (draftkings) beats +115; home: -120 (draftkings) beats -130
    assert (away_ml, away_book) == ("+125", "draftkings")
    assert (home_ml, home_book) == ("-120", "draftkings")


def test_no_match_returns_all_none():
    ev = _event("Vancouver Canucks", "Edmonton Oilers", [("fanduel", -130, 115)])
    assert odds_h2h.best_odds_for("TOR", "MTL", [ev]) == (None, None, None, None)


def test_wrong_date_is_skipped():
    ev = _event("Vancouver Canucks", "Edmonton Oilers", [("fanduel", -130, 115)])
    assert odds_h2h.best_odds_for("EDM", "VAN", [ev], game_date="2026-12-31") == (None, None, None, None)


def test_matches_accent_and_dot_team_names():
    # NAME_MAP needles are 'montreal' / 'st. louis'; odds_contains tolerates the
    # accent and the dot vs the feed's exact strings.
    ev = _event("Montréal Canadiens", "St. Louis Blues", [("fanduel", -140, 120)])
    away_ml, home_ml, away_book, home_book = odds_h2h.best_odds_for("STL", "MTL", [ev])
    assert (away_ml, home_ml) == ("+120", "-140")
    assert away_book == "fanduel" and home_book == "fanduel"
