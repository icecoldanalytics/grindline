"""
NHL club stats: api-web.nhle.com/v1/club-stats/{team}/now

Replaces: roster_stats:172 (used by update_fantasy and build_season_board)
and build_player_hub:384.

Note: this endpoint lists everyone who has played for the team this season,
including players since traded or released. Join it to nhl_roster by player
id to get the current roster (see roster_stats.py).
"""
from __future__ import annotations

from . import transport

SERVICE = "nhl"
URL = "https://api-web.nhle.com/v1/club-stats/{team}/now"


def fetch_club_stats(team: str) -> transport.FetchResult:
    """data = the raw payload: {"season", "skaters": [...], "goalies": [...]}.
    The caller compares data["season"] with the current season to label
    stats as this season's or last season's."""
    return transport.get_json(URL.format(team=team), service=SERVICE,
                              label=f"club-stats/{team}")


def stats_by_player(payload: dict) -> dict:
    """{player_id: stat dict} for skaters and goalies."""
    out = {}
    for group in ("skaters", "goalies"):
        for p in payload.get(group, []):
            if p.get("playerId") is not None:
                out[p["playerId"]] = {**p, "group": group}
    return out
