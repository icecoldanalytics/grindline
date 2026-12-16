"""
NHL boxscore: api-web.nhle.com/v1/gamecenter/{game_id}/boxscore

Replaces: update_roi:184, update_prop_roi:155, build_season_board:185,
build_player_hub:439. The starting-goalie rule (flagged starter, else the
goalie with the most ice time) is copied in update_roi and build_player_hub
today; starting_goalie() is the single version.
"""
from __future__ import annotations

from typing import Optional

from . import transport

SERVICE = "nhl"
URL = "https://api-web.nhle.com/v1/gamecenter/{game_id}/boxscore"


def fetch_boxscore(game_id: int) -> transport.FetchResult:
    """data = the raw boxscore payload."""
    return transport.get_json(URL.format(game_id=game_id), service=SERVICE,
                              label=f"boxscore/{game_id}")


def _toi_seconds(toi: str) -> int:
    try:
        minutes, seconds = toi.split(":")
        return int(minutes) * 60 + int(seconds)
    except (AttributeError, ValueError):
        return 0


def starting_goalie(box: dict, side: str) -> Optional[dict]:
    """Starter for `side` ("awayTeam" or "homeTeam"):
    {"player_id", "name"}, or None if no goalie is listed."""
    goalies = box.get("playerByGameStats", {}).get(side, {}).get("goalies", [])
    if not goalies:
        return None
    starter = next((g for g in goalies if g.get("starter") is True), None)
    if starter is None:
        starter = max(goalies, key=lambda g: _toi_seconds(g.get("toi", "0:00")))
    return {
        "player_id": starter.get("playerId"),
        "name": (starter.get("name") or {}).get("default"),
    }


def side_for_team(box: dict, team: str) -> str:
    return "awayTeam" if box.get("awayTeam", {}).get("abbrev") == team else "homeTeam"


def skater_stats(box: dict) -> dict:
    """{player_id: skater stat dict} for both teams (forwards and defense)."""
    out = {}
    pbs = box.get("playerByGameStats", {})
    for side in ("awayTeam", "homeTeam"):
        for group in ("forwards", "defense"):
            for p in pbs.get(side, {}).get(group, []):
                if p.get("playerId") is not None:
                    out[p["playerId"]] = p
    return out
