"""Tests for schedule_utils — the shared games_on / teams_on_date helpers.

These were duplicated in update_dashboard.py and build_season_board.py. The
tests pin the two behaviors that matter for rest/B2B counting: regular-season
only, and the Finding #37 postponed/cancelled exclusion.
"""
import schedule_utils


GAMES = {
    "1": {"game_id": 1, "date": "2026-12-09", "start_time_utc": "2026-12-10T00:00:00Z",
          "away": "EDM", "home": "VAN", "game_type": 2, "schedule_state": "OK"},
    "2": {"game_id": 2, "date": "2026-12-09", "start_time_utc": "2026-12-10T01:00:00Z",
          "away": "BOS", "home": "MTL", "game_type": 2, "schedule_state": "PPD"},   # postponed
    "3": {"game_id": 3, "date": "2026-12-09", "start_time_utc": "2026-12-10T02:00:00Z",
          "away": "SJS", "home": "LAK", "game_type": 1, "schedule_state": "OK"},     # preseason
    "4": {"game_id": 4, "date": "2026-12-08", "start_time_utc": "",
          "away": "TOR", "home": "OTT", "game_type": 2, "schedule_state": "OK"},
}


def test_games_on_returns_all_states_and_types_sorted():
    ids = [g["game_id"] for g in schedule_utils.games_on(GAMES, "2026-12-09")]
    # unfiltered — includes the postponed + preseason games; sorted by start time
    assert ids == [1, 2, 3]


def test_games_on_empty_for_a_date_with_no_games():
    assert schedule_utils.games_on(GAMES, "2099-01-01") == []


def test_teams_on_date_regular_season_only_and_excludes_postponed():
    # BOS/MTL postponed (#37) and SJS/LAK preseason are both excluded.
    assert schedule_utils.teams_on_date(GAMES, "2026-12-09") == {"EDM", "VAN"}


def test_teams_on_date_other_day():
    assert schedule_utils.teams_on_date(GAMES, "2026-12-08") == {"TOR", "OTT"}


def test_teams_on_date_empty_when_no_qualifying_games():
    # A date whose only games are postponed/preseason yields an empty set.
    only_bad = {
        "x": {"game_id": 9, "date": "2026-12-20", "start_time_utc": "",
              "away": "BOS", "home": "MTL", "game_type": 2, "schedule_state": "CNCL"},
    }
    assert schedule_utils.teams_on_date(only_bad, "2026-12-20") == set()
