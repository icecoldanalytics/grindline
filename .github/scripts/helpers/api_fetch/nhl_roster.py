"""
NHL current roster: api-web.nhle.com/v1/roster/{team}/current

Replaces: roster_stats:147 (used by update_fantasy, build_season_board,
build_player_hub). This is the authoritative list of who is on a team now.
"""
from __future__ import annotations

from . import transport

SERVICE = "nhl"
URL = "https://api-web.nhle.com/v1/roster/{team}/current"
GROUPS = ("forwards", "defensemen", "goalies")


def fetch_current_roster(team: str) -> transport.FetchResult:
    """data = {player_id: {first_name, last_name, position, group}}.
    None on failure, never {} - an empty roster and a failed fetch must
    never look the same (the 2026-09-25 Player Hub incident)."""
    result = transport.get_json(URL.format(team=team), service=SERVICE,
                                label=f"roster/{team}")
    if not result.ok:
        return result
    payload = result.data
    if not any(isinstance(payload.get(g), list) for g in GROUPS):
        return result.fail("roster payload has none of forwards/defensemen/goalies")
    players = {}
    for group in GROUPS:
        for p in payload.get(group, []):
            players[p["id"]] = {
                "first_name": (p.get("firstName") or {}).get("default", ""),
                "last_name": (p.get("lastName") or {}).get("default", ""),
                "position": p.get("positionCode", ""),
                "group": group,
            }
    result.data = players
    return result
