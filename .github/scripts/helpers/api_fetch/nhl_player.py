"""
NHL player endpoints:
  api-web.nhle.com/v1/player/{id}/game-log/{season}/{game_type}
  api-web.nhle.com/v1/player/{id}/landing

Replaces: build_player_hub:483 (game log) and 507 (landing).
"""
from __future__ import annotations

from . import transport

SERVICE = "nhl"
GAME_LOG_URL = "https://api-web.nhle.com/v1/player/{player_id}/game-log/{season}/{game_type}"
LANDING_URL = "https://api-web.nhle.com/v1/player/{player_id}/landing"


def fetch_game_log(player_id: int, season: str, game_type: int = 2) -> transport.FetchResult:
    """data = list of games, most recent first ([] if none played)."""
    result = transport.get_json(
        GAME_LOG_URL.format(player_id=player_id, season=season, game_type=game_type),
        service=SERVICE, label=f"game-log/{player_id}/{game_type}",
    )
    if result.ok:
        log = result.data.get("gameLog")
        if not isinstance(log, list):
            return result.fail("game-log payload has no gameLog list")
        result.data = log
    return result


def fetch_landing(player_id: int) -> transport.FetchResult:
    """data = the raw landing payload (bio, seasonTotals, ...)."""
    return transport.get_json(LANDING_URL.format(player_id=player_id), service=SERVICE,
                              label=f"landing/{player_id}")
