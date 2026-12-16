"""
NHL schedule: api-web.nhle.com/v1/schedule/{date}

The endpoint returns a whole week (`gameWeek`) starting at {date}. Most
callers only want the games on that exact date, so fetch_games_on() filters
for them.

Replaces: update_ticker:33, update_dashboard:29 and 91,
build_season_board:127 and 146, emailer daily_email:79, 146, 159, 205, 238.
"""
from __future__ import annotations

from . import transport

SERVICE = "nhl"
URL = "https://api-web.nhle.com/v1/schedule/{date}"


def fetch_schedule_week(date: str) -> transport.FetchResult:
    """data = the raw payload ({"gameWeek": [...], ...}) for the week from `date` (YYYY-MM-DD)."""
    result = transport.get_json(URL.format(date=date), service=SERVICE,
                                label=f"schedule/{date}")
    if result.ok and not isinstance(result.data.get("gameWeek"), list):
        result.fail("schedule payload has no gameWeek list")
    return result


def fetch_games_on(date: str) -> transport.FetchResult:
    """data = list of game dicts scheduled on exactly `date` ([] on an off day)."""
    result = fetch_schedule_week(date)
    if result.ok:
        result.data = next(
            (day.get("games", []) for day in result.data["gameWeek"] if day.get("date") == date),
            [],
        )
    return result


def teams_playing_on(date: str) -> transport.FetchResult:
    """data = set of team abbreviations with a game on `date`.
    Used for back-to-back and rest checks."""
    result = fetch_games_on(date)
    if result.ok:
        result.data = {
            g[side]["abbrev"]
            for g in result.data
            for side in ("awayTeam", "homeTeam")
            if g.get(side, {}).get("abbrev")
        }
    return result
