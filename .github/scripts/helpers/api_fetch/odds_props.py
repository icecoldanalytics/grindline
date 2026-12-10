"""
The Odds API - player props:
  /v4/sports/icehockey_nhl/events               (upcoming events)
  /v4/sports/icehockey_nhl/events/{id}/odds     (one event, one market)

Replaces: update_fantasy:420 (events) and 442 (event odds).
"""
from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional

from . import transport
from .teams import from_odds
import settings

SERVICE = "odds_api"
EVENTS_URL = "https://api.the-odds-api.com/v4/sports/icehockey_nhl/events"
EVENT_ODDS_URL = "https://api.the-odds-api.com/v4/sports/icehockey_nhl/events/{event_id}/odds"
EASTERN = settings.NHL_TZ

# The API answers these when a market isn't offered for an event. Not an outage.
UNAVAILABLE_STATUSES = {400, 404, 422}


def fetch_events(api_key: str) -> transport.FetchResult:
    """data = every upcoming event. Not limited to one date, so filter with events_on()."""
    if not api_key:
        return transport.FetchResult(False, SERVICE, EVENTS_URL, error="no API key")
    result = transport.get_json(EVENTS_URL, params={"apiKey": api_key}, service=SERVICE,
                                label="odds/events", max_retries=3)
    if result.ok and not isinstance(result.data, list):
        result.fail("events payload is not a list")
    return result


def local_game_date(commence_time: Optional[str]) -> Optional[str]:
    """NHL calendar date (US Eastern) of an event's start time."""
    if not commence_time:
        return None
    try:
        dt = datetime.fromisoformat(commence_time.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(EASTERN).strftime("%Y-%m-%d")


def events_on(events: Iterable[dict], date_eastern: str) -> list:
    return [e for e in events if local_game_date(e.get("commence_time")) == date_eastern]


def fetch_event_market(api_key: str, event_id: str, market: str,
                       regions: str = settings.ODDS_REGIONS) -> transport.FetchResult:
    """data = the event payload with bookmakers for one market.
    Check is_unavailable(result) to tell "market not offered" from a failure."""
    url = EVENT_ODDS_URL.format(event_id=event_id)
    if not api_key:
        return transport.FetchResult(False, SERVICE, url, error="no API key")
    return transport.get_json(
        url,
        params={"apiKey": api_key, "regions": regions, "markets": market,
                "oddsFormat": "american"},
        service=SERVICE, label=f"odds/event/{market}", max_retries=3,
    )


def is_unavailable(result: transport.FetchResult) -> bool:
    return not result.ok and result.status_code in UNAVAILABLE_STATUSES


def outcomes(payload: dict, market: str) -> list:
    """Flat prop rows from one event-market payload."""
    rows = []
    away_full = payload.get("away_team")
    home_full = payload.get("home_team")
    game = f"{away_full} @ {home_full}"
    # Canonical abbrevs resolved once here (Finding #5): downstream readers
    # compare these exactly instead of re-matching the full names. away_abbrev
    # is also a 'game_abbrev' = "AWAY @ HOME" for convenience. None if the Odds
    # API ever sends a team name we don't recognise.
    away_abbrev = from_odds(away_full)
    home_abbrev = from_odds(home_full)
    game_abbrev = (f"{away_abbrev} @ {home_abbrev}"
                   if away_abbrev and home_abbrev else None)
    for bm in payload.get("bookmakers", []):
        for mk in bm.get("markets", []):
            for o in mk.get("outcomes", []):
                if not o.get("description") or o.get("price") is None:
                    continue
                rows.append({
                    "player": o["description"],
                    "market": mk.get("key", market),
                    "book": bm.get("key", ""),
                    "side": o.get("name", ""),
                    "line": o.get("point"),
                    "price": o["price"],
                    "game": game,
                    "away_abbrev": away_abbrev,
                    "home_abbrev": home_abbrev,
                    "game_abbrev": game_abbrev,
                })
    return rows
