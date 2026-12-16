"""
Team reference data in one place.

Today the team list is copied into several scripts. Every api_fetch module
reads it from here instead. Later this becomes the `teams` table.

Abbreviations are the NHL's own (api-web.nhle.com). Sources that use other
codes are mapped to these.
"""

TEAMS = [
    "ANA", "BOS", "BUF", "CAR", "CBJ", "CGY", "CHI", "COL",
    "DAL", "DET", "EDM", "FLA", "LAK", "MIN", "MTL", "NJD",
    "NSH", "NYI", "NYR", "OTT", "PHI", "PIT", "SEA", "SJS",
    "STL", "TBL", "TOR", "UTA", "VAN", "VGK", "WPG", "WSH",
]

# ESPN codes that differ from the NHL's. Every other ESPN code matches.
ESPN_TO_NHL = {"LA": "LAK", "NJ": "NJD", "SJ": "SJS", "TB": "TBL"}


def from_espn(abbrev: str) -> str:
    """NHL abbreviation for an ESPN team code."""
    code = (abbrev or "").upper()
    return ESPN_TO_NHL.get(code, code)


def from_odds(full_name):
    """NHL abbreviation for an Odds API full team name, or None if unknown.

    "Montréal Canadiens" -> "MTL", "St Louis Blues" -> "STL". Accent- and
    dot-tolerant (Finding #5), via names.NAME_MAP / odds_contains. Stamping
    this onto odds records at fetch time (odds_h2h, odds_props) lets every
    downstream reader compare abbrevs exactly, instead of re-running a fuzzy
    name match of its own. Returns None rather than a guess when no team
    matches, so a feed rename surfaces as a missing abbrev, not a wrong one."""
    import names
    if not full_name:
        return None
    for abbr in TEAMS:
        needle = names.NAME_MAP.get(abbr.lower())
        if needle and names.odds_contains(needle, full_name):
            return abbr
    return None
