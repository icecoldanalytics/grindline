"""Shared team-name + name-matching tests (Finding #57).

Covers names.py: normalize_name, normalize_name_loose, fold_accents,
odds_contains, and the team-data dicts. These are the functions that join
model/odds/boxscore strings to rosters and teams; a silent regression here
re-opens Findings #5 (MTL/STL odds lost) and #28 (accented props never graded).
"""
import names


# ── fold_accents ──────────────────────────────────────────────────────────
def test_fold_accents_strips_diacritics():
    assert names.fold_accents("Montréal") == "Montreal"
    assert names.fold_accents("Lafrenière") == "Lafreniere"


def test_fold_accents_none_and_empty():
    assert names.fold_accents("") == ""
    assert names.fold_accents(None) == ""


# ── normalize_name (keeps hyphens/apostrophes/dots) ─────────────────────────
def test_normalize_name_keeps_punctuation_folds_accents():
    assert names.normalize_name("Barré-Boulet") == "barre-boulet"
    assert names.normalize_name("O'Reilly") == "o'reilly"


def test_normalize_name_folds_curly_apostrophe():
    # curly and modifier apostrophes both fold to a straight one
    assert names.normalize_name("O’Reilly") == "o'reilly"
    assert names.normalize_name("OʼReilly") == "o'reilly"


def test_normalize_name_collapses_whitespace_and_lowercases():
    assert names.normalize_name("  Connor   McDavid ") == "connor mcdavid"


def test_normalize_name_empty():
    assert names.normalize_name("") == ""
    assert names.normalize_name(None) == ""


# ── normalize_name_loose (drops dots + apostrophes, for boxscore matching) ──
def test_normalize_name_loose_drops_dots_and_apostrophes():
    assert names.normalize_name_loose("T.J. Oshie") == "tj oshie"
    assert names.normalize_name_loose("O'Reilly") == "oreilly"


# ── odds_contains (Finding #5: accent/dot-tolerant team matching) ───────────
def test_odds_contains_accents_and_dots():
    assert names.odds_contains("montreal", "Montréal Canadiens") is True
    assert names.odds_contains("st. louis", "St Louis Blues") is True


def test_odds_contains_plain_substring():
    assert names.odds_contains("boston", "Boston Bruins") is True
    assert names.odds_contains("boston", "Toronto Maple Leafs") is False


# ── team-data dicts stay in step (all 32 current teams, same keys) ──────────
def test_team_dicts_have_32_current_teams():
    assert len(names.FULL_NAMES) == 32
    assert len(names.NAME_MAP) == 32


def test_team_dicts_share_the_same_abbrevs():
    full = set(names.FULL_NAMES)
    assert full == {k.upper() for k in names.NAME_MAP}
    assert full == set(names.CITY_NAMES)
    assert full == set(names.TEAM_NAMES)


def test_retired_ari_not_present_utah_is():
    # ARI relocated to UTA; the shared list must not carry the retired code.
    assert "ARI" not in names.FULL_NAMES
    assert "UTA" in names.FULL_NAMES


# ── full Odds-API name -> abbrev resolution ─────────────────────────────────
# update_prop_roi.team_abbrev() dropped its own TEAM_ABBREV_SEARCH copy and now
# resolves a full Odds-API team string to an abbrev by taking the FIRST NAME_MAP
# needle that odds_contains() matches. These pin that behavior at the shared
# level (where a regression would originate), incl. the ordering and quirk cases
# the old local matcher handled: NYR before NYI, Montréal/St Louis accents+dots,
# and "Utah Hockey Club" vs "Utah Mammoth".
def _abbrev_from_full(full_name):
    for abbrev, needle in names.NAME_MAP.items():
        if names.odds_contains(needle, full_name):
            return abbrev.upper()
    return None


def test_full_name_resolution_all_32_round_trip():
    # Every official full name resolves back to its own abbrev.
    for abbrev, full in names.FULL_NAMES.items():
        assert _abbrev_from_full(full) == abbrev, f"{full} -> {_abbrev_from_full(full)} != {abbrev}"


def test_full_name_resolution_quirks_and_ordering():
    assert _abbrev_from_full("New York Rangers") == "NYR"      # before NYI in NAME_MAP
    assert _abbrev_from_full("New York Islanders") == "NYI"
    assert _abbrev_from_full("Montréal Canadiens") == "MTL"    # accents
    assert _abbrev_from_full("St Louis Blues") == "STL"        # missing dot
    assert _abbrev_from_full("St. Louis Blues") == "STL"       # with dot
    assert _abbrev_from_full("Utah Hockey Club") == "UTA"      # old name
    assert _abbrev_from_full("Utah Mammoth") == "UTA"          # current name
    assert _abbrev_from_full("Some Unknown Team") is None
    assert _abbrev_from_full("") is None
