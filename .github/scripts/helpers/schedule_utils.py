"""Shared schedule helpers over a loaded games.json `data` dict.

`games_on` and `teams_on_date` were defined identically in update_dashboard.py
and build_season_board.py (each reading its own module-global GAMES). This is
the one copy; callers pass their games dict in.

`games` is games.json's `data`: {game_id: {date, start_time_utc, game_id,
away, home, game_type, state, schedule_state, ...}}.
"""
from __future__ import annotations

import settings


def games_on(games: dict, date_str: str) -> list:
    """Every game on the NHL's own game date, all states/types, ordered by
    start time then game id (the order the old schedule/{date} call gave)."""
    return sorted((g for g in games.values() if g["date"] == date_str),
                  key=lambda g: (g["start_time_utc"] or "", g["game_id"]))


def teams_on_date(games: dict, date_str: str) -> set:
    """Set of team abbrevs that played a REGULAR-SEASON game on date_str, used
    for rest-day / back-to-back counting.

    Regular season only (gameType == 2): the Rest Edge backtest's data source
    never contained a preseason game, so the validated record was always
    regular-season-only. Finding #37: a postponed/cancelled game is listed on
    its original date like a normal game but never happened, so it must not
    count toward rest-day or B2B counting.
    """
    teams: set = set()
    for g in games_on(games, date_str):
        if g["game_type"] != settings.REGULAR_SEASON:
            continue
        if g.get("schedule_state") in settings.POSTPONED_SCHEDULE_STATES:
            continue
        teams.add(g["away"])
        teams.add(g["home"])
    return teams
