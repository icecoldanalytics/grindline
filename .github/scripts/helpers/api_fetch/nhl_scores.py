"""
NHL scores: api-web.nhle.com/v1/score/{date}

Replaces: update_scores:23, update_dashboard:64, capture_signals:83,
update_roi:118 and 222, update_prop_roi:138, calculate_signal_stats:16 and 46,
emailer daily_email:106.
"""
from __future__ import annotations

from . import transport

SERVICE = "nhl"
URL = "https://api-web.nhle.com/v1/score/{date}"

REGULAR_SEASON = 2
FINAL_STATES = {"OFF", "FINAL"}


def fetch_scores(date: str) -> transport.FetchResult:
    """data = list of game dicts for `date` (YYYY-MM-DD), [] if none."""
    result = transport.get_json(URL.format(date=date), service=SERVICE,
                                label=f"score/{date}")
    if result.ok:
        games = result.data.get("games")
        if not isinstance(games, list):
            return result.fail("score payload has no games list")
        result.data = games
    return result


def regular_season(games: list) -> list:
    return [g for g in games if g.get("gameType") == REGULAR_SEASON]


def finished(games: list) -> list:
    return [g for g in games if g.get("gameState") in FINAL_STATES]


def summary(game: dict) -> dict:
    """The fields most callers read, under flat names."""
    away, home = game.get("awayTeam", {}), game.get("homeTeam", {})
    return {
        "game_id": game.get("id"),
        "game_type": game.get("gameType"),
        "state": game.get("gameState"),
        "start_time_utc": game.get("startTimeUTC"),
        "away": away.get("abbrev"),
        "home": home.get("abbrev"),
        "away_score": away.get("score"),
        "home_score": home.get("score"),
        "period": (game.get("periodDescriptor") or {}).get("number"),
    }
