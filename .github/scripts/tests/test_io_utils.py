"""Tests for io_utils.sanity_check_or_abort — the shared pre-write guard.

sanity_check_or_abort replaced two near-identical per-script copies
(build_player_hub, build_schedule_analysis) that differed only in HOW they
counted an output object and the noun in the abort message. The shared version
takes a `count` function + a `noun`, so each caller keeps its own unit. These
pin the contract: first run / zero-old always pass; a new count at or above
(threshold x old) passes; below it aborts with SystemExit(1) and a message
naming the caller's noun and both totals.

(atomic_write_json has its behavior exercised indirectly by the prod writers;
this file covers the counting/abort logic, which is pure and easy to pin.)
"""
import io
from contextlib import redirect_stdout

import pytest

import io_utils


def _hub_count(obj):
    return len(obj.get("players", {})) + len(obj.get("goalies", {}))


def _team_games_count(obj):
    return sum(t.get("games", 0) for t in obj.get("teams", {}).values())


def _run(previous, new_data, count, noun):
    """Return (outcome, stdout) where outcome is 'pass' or the SystemExit code."""
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            io_utils.sanity_check_or_abort(previous, new_data, count=count, noun=noun)
        return "pass", buf.getvalue()
    except SystemExit as e:
        return e.code, buf.getvalue()


# --- first run / nothing to compare against: always allowed through ---

def test_first_run_no_previous_passes():
    outcome, _ = _run(None, {"players": {}, "goalies": {}}, _hub_count, "players/goalies")
    assert outcome == "pass"


def test_zero_old_total_passes():
    # An empty previous file (old_total == 0) can't be compared; a rebuild
    # from empty up to a full file must not be mistaken for shrinkage.
    outcome, _ = _run({"teams": {"A": {"games": 0}}},
                      {"teams": {"A": {"games": 82}}},
                      _team_games_count, "total team-games")
    assert outcome == "pass"


# --- healthy-sized new file passes; gutted new file aborts ---

def test_at_or_above_threshold_passes():
    prev = {"players": {str(i): 1 for i in range(900)},
            "goalies": {str(i): 1 for i in range(100)}}          # 1000
    new = {"players": {str(i): 1 for i in range(850)},
           "goalies": {str(i): 1 for i in range(100)}}           # 950 == 95%
    outcome, _ = _run(prev, new, _hub_count, "players/goalies")
    assert outcome == "pass"


def test_below_threshold_aborts_with_hub_noun():
    prev = {"players": {str(i): 1 for i in range(900)},
            "goalies": {str(i): 1 for i in range(100)}}          # 1000
    new = {"players": {str(i): 1 for i in range(700)},
           "goalies": {str(i): 1 for i in range(50)}}            # 750 == 75%
    outcome, out = _run(prev, new, _hub_count, "players/goalies")
    assert outcome == 1
    assert "750 players/goalies" in out
    assert "1000" in out
    assert "Keeping the previous file" in out


def test_below_threshold_aborts_with_schedule_noun():
    prev = {"teams": {"A": {"games": 82}, "B": {"games": 82}}}   # 164
    new = {"teams": {"A": {"games": 60}, "B": {"games": 60}}}    # 120 == 73%
    outcome, out = _run(prev, new, _team_games_count, "total team-games")
    assert outcome == 1
    assert "120 total team-games" in out
    assert "164" in out


def test_each_caller_counts_in_its_own_unit():
    # Same shrink ratio, different count functions -> the noun and totals in
    # the message are the caller's, proving `count`/`noun` are honored.
    hub_outcome, hub_out = _run(
        {"players": {str(i): 1 for i in range(10)}, "goalies": {}},
        {"players": {str(i): 1 for i in range(3)}, "goalies": {}},
        _hub_count, "players/goalies")
    team_outcome, team_out = _run(
        {"teams": {"A": {"games": 10}}},
        {"teams": {"A": {"games": 3}}},
        _team_games_count, "total team-games")
    assert hub_outcome == 1 and team_outcome == 1
    assert "players/goalies" in hub_out and "total team-games" in team_out
