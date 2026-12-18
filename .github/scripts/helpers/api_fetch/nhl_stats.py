"""
NHL stats REST API (api.nhle.com/stats/rest/en):
  team/summary     - team rates (goals for/against per game, PP%, PK%)
  skater/realtime  - per-skater realtime stats (blocked shots, hits, ...)

Replaces: build_player_hub:339 (team summary) and 568 (skater realtime).
"""
from __future__ import annotations

from typing import Optional

from . import transport

SERVICE = "nhl_stats"
BASE = "https://api.nhle.com/stats/rest/en"
PAGE_SIZE = 100


def _cayenne(season: str, game_type: int, extra: Optional[str]) -> str:
    # Since 2026-12-17 the API only accepts the season as a range, in this
    # exact order; "seasonId=X and gameTypeId=N" now gets HTTP 400
    # "Unsupported request (SEASON)". <=X and >=X is the same one season.
    expr = f"gameTypeId={game_type} and seasonId<={season} and seasonId>={season}"
    return f"{expr} and {extra}" if extra else expr


# Unique id of a row, per entity. Pages are sorted by it so rows can't shift
# between pages (unsorted paging can repeat or skip a row).
ID_FIELD = {"skater": "playerId", "goalie": "playerId", "team": "teamId"}


def fetch_report(entity: str, report: str, season: str,
                 game_type: int = 2) -> transport.FetchResult:
    """data = every row of a league-wide report, e.g.
    fetch_report("skater", "summary", "20262027").

    Paged, PAGE_SIZE rows per call: since early Dec 2026 the API returns at
    most 100 rows per call whatever `limit` asks for (limit=-1 used to give
    the whole league; it now gives 100 of ~800 skaters). Fails if any page
    fails, if the rows don't add up to the API's `total`, or if a row id
    repeats - never a partial league passed off as the whole one."""
    id_field = ID_FIELD[entity]
    rows: list = []
    start = 0
    while True:
        result = transport.get_json(
            f"{BASE}/{entity}/{report}",
            # isAggregate/isGame are required since 2026-12-17 (else HTTP 400
            # "Unsupported request (PARAM)"); false/false = one row per player
            # for the season, as the API returned by default before.
            params={"isAggregate": "false", "isGame": "false",
                    "cayenneExp": _cayenne(season, game_type, None),
                    "sort": f'[{{"property":"{id_field}","direction":"ASC"}}]',
                    "limit": PAGE_SIZE, "start": start},
            service=SERVICE, label=f"{entity}-{report}/{season}/{start}",
        )
        if not result.ok:
            return result
        page, total = result.data.get("data"), result.data.get("total")
        if not isinstance(page, list) or not isinstance(total, int):
            return result.fail(f"{entity}/{report} payload has no data list or total")
        rows.extend(page)
        start += len(page)
        if not page or start >= total:
            break
    if len(rows) != total:
        return result.fail(f"{entity}/{report} returned {len(rows)} of {total} rows")
    ids = [r.get(id_field) for r in rows]
    if None in ids or len(set(ids)) != len(ids):
        return result.fail(f"{entity}/{report}: {len(ids) - len(set(ids))} repeated or missing "
                           f"{id_field} across pages")
    result.data = rows
    return result


def fetch_team_summary(season: str, game_type: int = 2) -> transport.FetchResult:
    """data = list of team rows (teamFullName, goalsForPerGame, ...).
    One call covers all teams."""
    result = transport.get_json(
        f"{BASE}/team/summary",
        params={"cayenneExp": _cayenne(season, game_type, None)},
        service=SERVICE, label=f"team-summary/{season}",
    )
    if result.ok:
        rows = result.data.get("data")
        if not isinstance(rows, list):
            return result.fail("team summary payload has no data list")
        result.data = rows
    return result


def fetch_skater_realtime(season: str, game_type: int = 2,
                          extra_filter: Optional[str] = None) -> transport.FetchResult:
    """data = every row across all pages. extra_filter is added to the
    cayenneExp, e.g. "positionCode='D'".

    If any page fails, the whole result fails. build_player_hub today keeps
    the pages it already has and carries on, so a failure can silently
    drop players."""
    rows: list = []
    start = 0
    last = None
    while True:
        last = transport.get_json(
            f"{BASE}/skater/realtime",
            params={"cayenneExp": _cayenne(season, game_type, extra_filter),
                    "limit": PAGE_SIZE, "start": start},
            service=SERVICE, label=f"skater-realtime/{season}/{start}",
        )
        if not last.ok:
            return last
        page = last.data.get("data")
        if not isinstance(page, list):
            return last.fail("skater realtime payload has no data list")
        rows.extend(page)
        start += len(page)
        if not page or start >= last.data.get("total", 0):
            break
    last.data = rows
    return last
