#!/usr/bin/env python3
"""Finding #5 guard: every Odds API team name matches exactly one team.

Offline test (no API key, no network) that asserts names.odds_contains() maps
each of the 32 current Odds API full team-name spellings to its own abbrev -
and to no OTHER team. This is the regression test the audit asked for after
"Montréal Canadiens" / "St Louis Blues" silently failed the old accent- and
dot-blind substring match (the ticker, dashboard, prop grading and Rest Edge
email all lost those games' odds).

Run: python .github/scripts/one_time/check_odds_team_names.py
Exits non-zero on any unmatched or ambiguous team, so it can gate CI.

ODDS_API_NAMES below is the-odds-api.com's exact icehockey_nhl spellings. If
the Odds API renames or adds a team, update this dict and names.NAME_MAP
together - this test is what catches them drifting apart.
"""
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "helpers"))
from names import NAME_MAP, odds_contains  # noqa: E402

ODDS_API_NAMES = {
    "ANA": "Anaheim Ducks", "BOS": "Boston Bruins", "BUF": "Buffalo Sabres",
    "CGY": "Calgary Flames", "CAR": "Carolina Hurricanes", "CHI": "Chicago Blackhawks",
    "COL": "Colorado Avalanche", "CBJ": "Columbus Blue Jackets", "DAL": "Dallas Stars",
    "DET": "Detroit Red Wings", "EDM": "Edmonton Oilers", "FLA": "Florida Panthers",
    "LAK": "Los Angeles Kings", "MIN": "Minnesota Wild", "MTL": "Montréal Canadiens",
    "NSH": "Nashville Predators", "NJD": "New Jersey Devils", "NYI": "New York Islanders",
    "NYR": "New York Rangers", "OTT": "Ottawa Senators", "PHI": "Philadelphia Flyers",
    "PIT": "Pittsburgh Penguins", "SJS": "San Jose Sharks", "SEA": "Seattle Kraken",
    "STL": "St Louis Blues", "TBL": "Tampa Bay Lightning", "TOR": "Toronto Maple Leafs",
    "UTA": "Utah Mammoth", "VAN": "Vancouver Canucks", "VGK": "Vegas Golden Knights",
    "WSH": "Washington Capitals", "WPG": "Winnipeg Jets",
}


def main():
    problems = []

    if len(ODDS_API_NAMES) != 32:
        problems.append(f"expected 32 teams, have {len(ODDS_API_NAMES)}")

    for abbr, full in ODDS_API_NAMES.items():
        needle = NAME_MAP.get(abbr.lower())
        if needle is None:
            problems.append(f"{abbr}: no NAME_MAP entry")
            continue
        if not odds_contains(needle, full):
            problems.append(f"{abbr}: needle {needle!r} does not match Odds API {full!r}")
        # The needle must identify exactly this team, never a second one
        # (e.g. 'new york' must not match both NYR and NYI).
        matched = [a for a, f in ODDS_API_NAMES.items() if odds_contains(needle, f)]
        if matched != [abbr]:
            problems.append(f"{abbr}: needle {needle!r} is ambiguous - matches {matched}")

    if problems:
        print(f"::error::odds team-name check FAILED ({len(problems)} problem(s)):")
        for p in problems:
            print(f"  - {p}")
        return 1

    print(f"odds team-name check OK: all {len(ODDS_API_NAMES)} Odds API names map "
          f"to exactly their own team.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
