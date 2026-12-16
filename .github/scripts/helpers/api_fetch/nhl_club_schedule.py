"""
NHL club season schedule: api-web.nhle.com/v1/club-schedule-season/{team}/{season}

Replaces: build_schedule_analysis:166, build_season_board:173, build_player_hub:372.
"""
from __future__ import annotations

from . import transport

SERVICE = "nhl"
URL = "https://api-web.nhle.com/v1/club-schedule-season/{team}/{season}"


def fetch_club_schedule(team: str, season: str) -> transport.FetchResult:
    """data = the team's games for `season` (e.g. "20262027"), sorted by gameDate.
    Unlike build_player_hub today, a failed fetch gives None, not [],
    so a missing schedule can't pass as a team with no games."""
    result = transport.get_json(URL.format(team=team, season=season), service=SERVICE,
                                label=f"club-schedule/{team}")
    if result.ok:
        games = result.data.get("games")
        if not isinstance(games, list):
            return result.fail("club schedule payload has no games list")
        result.data = sorted(games, key=lambda g: g.get("gameDate", ""))
    return result
