"""
The Odds API - moneyline (h2h): /v4/sports/icehockey_nhl/odds

Replaces: update_ticker:64, update_dashboard:111, capture_signals:119,
emailer daily_email:58.

Today the four copies ask for different bookmakers (three books, all books,
or three books plus Pinnacle, which this plan never returns). Pass
`bookmakers` explicitly; DEFAULT_BOOKMAKERS matches the ticker and dashboard.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Sequence

from . import transport
from .teams import from_odds
import settings

EASTERN = settings.NHL_TZ


def game_date_eastern(event: dict) -> Optional[str]:
    """NHL calendar date (US Eastern) of an h2h event's start time, from its
    commence_time. Mirrors odds_props.local_game_date. Finding #24: odds
    matchers compare this to tonight's game date so a right-teams/wrong-date
    event (e.g. a same-matchup game on another night in a stale snapshot) is
    never matched. Returns None if commence_time is missing/unparseable."""
    commence_time = event.get("commence_time")
    if not commence_time:
        return None
    try:
        dt = datetime.fromisoformat(commence_time.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(EASTERN).strftime("%Y-%m-%d")


def _with_abbrevs(event: dict) -> dict:
    """Add canonical home_abbrev/away_abbrev to an event (Finding #5), resolved
    once at fetch time so downstream readers compare abbrevs exactly instead of
    re-matching full names. None if a team name isn't recognised. The full
    home_team/away_team strings are kept unchanged."""
    return {
        **event,
        "away_abbrev": from_odds(event.get("away_team")),
        "home_abbrev": from_odds(event.get("home_team")),
    }

SERVICE = "odds_api"
URL = "https://api.the-odds-api.com/v4/sports/icehockey_nhl/odds/"
DEFAULT_BOOKMAKERS = settings.BOOKMAKERS


def fetch_h2h(api_key: str, bookmakers: Optional[Sequence[str]] = DEFAULT_BOOKMAKERS,
              regions: str = settings.ODDS_REGIONS) -> transport.FetchResult:
    """data = list of events with bookmakers -> markets -> outcomes.
    bookmakers=None asks for every book in `regions` (capture_signals today).
    The API key travels as a query parameter and never reaches logs or results."""
    if not api_key:
        return transport.FetchResult(False, SERVICE, URL, error="no API key")
    params = {"apiKey": api_key, "regions": regions, "markets": "h2h",
              "oddsFormat": "american"}
    if bookmakers:
        params["bookmakers"] = ",".join(bookmakers)
    result = transport.get_json(URL, params=params, service=SERVICE, label="odds/h2h",
                                max_retries=3)
    if result.ok and not isinstance(result.data, list):
        result.fail("odds payload is not a list of events")
    elif result.ok:
        result.data = [_with_abbrevs(e) for e in result.data]
    return result


def only_books(events: list, books: Sequence[str] = DEFAULT_BOOKMAKERS) -> list:
    """Copy of `events` keeping only the given bookmakers, in the API's own
    order. fetch_data saves every book in one call (capture_signals needs
    them all); the ticker and dashboard filter back to settings.BOOKMAKERS
    with this, so their first-match prices stay as they were."""
    wanted = set(books)
    return [{**e, "bookmakers": [b for b in e.get("bookmakers", []) if b.get("key") in wanted]}
            for e in events]


def usage(result: transport.FetchResult) -> dict:
    """Credit headers for the planned api_usage table and the low-credit alert."""
    h = {k.lower(): v for k, v in result.headers.items()}

    def as_int(key):
        try:
            return int(float(h[key]))
        except (KeyError, ValueError):
            return None

    return {
        "service": SERVICE,
        "recorded_at": result.fetched_at,
        "requests_used": as_int("x-requests-used"),
        "requests_remaining": as_int("x-requests-remaining"),
        "last_cost": as_int("x-requests-last"),
    }


def moneyline(event: dict, book: str) -> Optional[dict]:
    """{team name: American price} from one book's h2h market, or None."""
    for bm in event.get("bookmakers", []):
        if bm.get("key") != book:
            continue
        for market in bm.get("markets", []):
            if market.get("key") == "h2h":
                return {o["name"]: o["price"] for o in market.get("outcomes", [])
                        if "name" in o and "price" in o}
    return None


def _american_rank(price: int) -> float:
    """Sort key where a larger value is MORE favorable to the bettor. For
    positive American odds that's the price itself (+150 beats +130); for
    negative, less negative is better (-110 beats -150), ranked by the implied
    decimal payout. Matches capture_signals.home_best_price's key exactly."""
    return (100 * 100 / abs(price)) if price < 0 else price


def best_price(event: dict, team_search: str):
    """(best American price, book key) for the team whose h2h outcome name
    matches `team_search` (accent/dot-tolerant, via names.odds_contains),
    taking the most bettor-favorable price across every book in the event.
    Finding #34: the ticker and dashboard used to show the FIRST book's price
    under a "best odds" label. Returns (None, None) if no book prices it."""
    from names import odds_contains   # lazy, matching teams.py's import pattern
    best_p = None
    best_book = None
    for bm in event.get("bookmakers", []):
        for market in bm.get("markets", []):
            if market.get("key") != "h2h":
                continue
            for o in market.get("outcomes", []):
                if "name" not in o or "price" not in o:
                    continue
                if odds_contains(team_search, o["name"]):
                    if best_p is None or _american_rank(o["price"]) > _american_rank(best_p):
                        best_p = o["price"]
                        best_book = bm.get("key")
    return best_p, best_book


def fmt_american(price: Optional[int]) -> Optional[str]:
    """American price as a display string: +150 / -150, or None."""
    if price is None:
        return None
    return f"+{price}" if price > 0 else str(price)


def best_odds_for(away_abbr: str, home_abbr: str, odds_data: list, game_date: Optional[str] = None):
    """Best (most bettor-favorable) moneyline per side for a game, matched by
    team abbreviation, across every book in the snapshot.

    Returns (away_ml, home_ml, away_book, home_book): prices are formatted
    strings (fmt_american), books are the Odds API book key or None. All None
    when no event matches.

    This was defined identically in update_dashboard.py and update_ticker.py;
    this is the one copy. Finding #34: the BEST price across books (not the
    first book's), plus the book that offered it, so "best odds" is verifiable.
    Finding #24: when game_date (Eastern YYYY-MM-DD) is given, an event on
    another date is skipped, so a right-teams/wrong-night event is never priced
    (both callers price multi-day windows). An event with no parseable
    commence date stays eligible.
    """
    from names import NAME_MAP, odds_contains   # lazy, matching best_price's pattern
    away_s = NAME_MAP.get(away_abbr.lower(), away_abbr.lower())
    home_s = NAME_MAP.get(home_abbr.lower(), home_abbr.lower())
    for event in odds_data:
        if game_date is not None:
            ed = game_date_eastern(event)
            if ed is not None and ed != game_date:
                continue
        teams = (event.get("home_team", ""), event.get("away_team", ""))
        if any(odds_contains(away_s, t) for t in teams) and any(odds_contains(home_s, t) for t in teams):
            away_p, away_book = best_price(event, away_s)
            home_p, home_book = best_price(event, home_s)
            return (fmt_american(away_p), fmt_american(home_p), away_book, home_book)
    return None, None, None, None
