"""Shared name data: player-name normalization AND the current-32-team NHL
name/abbreviation dicts (Finding #1: delete duplicate copies).

This is the single source of truth for both. It merges what used to be two
helper modules - the player-name normalizers here, and team_names.py's team
dicts (NAME_MAP / FULL_NAMES / CITY_NAMES / TEAM_NAMES) now at the bottom -
since both are team/player identity data that scripts matched on and both had
drifting duplicate copies. Import from here; team_names.py no longer exists.

── Player-name normalization ──────────────────────────────────────────────

There are two DELIBERATELY different name keys in this codebase, for two
different matching jobs. They are kept as two named functions here rather than
collapsed into one, because collapsing them would change who matches whom:

  normalize_name(name)
      Keeps hyphens AND apostrophes AND dots; strips accents and lowercases.
      Used where the two sides already spell punctuation the same way and the
      punctuation distinguishes real names - matching model / Odds-API output
      and roster strings (update_fantasy.py). "O'Reilly" stays "o'reilly",
      "Barré-Boulet" -> "barre-boulet".

  normalize_name_loose(name)
      Also strips apostrophes and dots. Used for matching against the NHL
      boxscore API, whose spelling of punctuation is inconsistent, so dropping
      it avoids false misses (update_prop_roi.py grading). "O'Reilly" ->
      "oreilly", "T.J. Oshie" -> "tj oshie".

fold_accents(text) is the shared accent-stripping primitive both build on, and
is also used directly for team-name matching (update_prop_roi.team_abbrev).

Before this module, normalize_name was defined twice (one keeping apostrophes,
one stripping them) and fold_accents once - a fix to one never reached the
other. Import from here; do not re-define.
"""

import unicodedata


def fold_accents(text):
    """"Lafrenière" -> "Lafreniere", "Montréal" -> "Montreal".

    Pure accent stripping only (NFKD + drop combining marks), matching the
    original fold_accents in update_prop_roi.py exactly. It does NOT fold curly
    apostrophes - normalize_name handles those itself, as its original did,
    while normalize_name_loose intentionally leaves fold_accents unchanged so
    prop-grading keys stay byte-identical to before this refactor."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def normalize_name(name):
    """Fold a player name to a comparable key, KEEPING hyphens, apostrophes and
    dots (they distinguish real names). Accents stripped, curly quotes folded
    to straight, lowercased, whitespace collapsed.

    "Barré-Boulet" -> "barre-boulet", "O'Reilly" -> "o'reilly". For matching
    model / Odds-API output against roster strings (update_fantasy.py). Byte-
    for-byte the original update_fantasy.normalize_name."""
    if not name:
        return ""
    name = str(name).replace("’", "'").replace("ʼ", "'")
    return " ".join(fold_accents(name).lower().split())


def normalize_name_loose(name):
    """Like normalize_name but ALSO drops apostrophes and dots, for matching
    against the NHL boxscore API whose punctuation spelling is inconsistent.

    "O'Reilly" -> "oreilly", "T.J. Oshie" -> "tj oshie". Used by prop grading
    (update_prop_roi.py). Byte-for-byte the original update_prop_roi.
    normalize_name: fold accents, strip ends, lowercase, drop dots and straight
    apostrophes - internal whitespace and curly apostrophes are left as-is, on
    purpose, so existing grading keys do not shift."""
    return fold_accents(name).strip().lower().replace(".", "").replace("'", "")


def odds_contains(needle, team_string):
    """True if NAME_MAP needle matches an Odds API team string, tolerant of
    accents and dots (Finding #5). The Odds API spells teams "Montréal
    Canadiens" and "St Louis Blues"; the needles are "montreal" and
    "st. louis". Folding accents and dropping dots on BOTH sides makes them
    match - a plain substring test never did, so MTL/STL odds were lost."""
    n = fold_accents(needle).lower().replace(".", "")
    t = fold_accents(team_string).lower().replace(".", "")
    return n in t


# ── Team name/abbreviation data (merged from the former team_names.py) ──────
# Single source of truth for current-32-team NHL name data. Before this,
# update_dashboard.py and update_scores.py each kept their own copy of the
# city-name dict; editing one without the other would silently break live
# score-card matching in index.html's updateLiveScores() (which joins
# dashboard cards to scores.json by city-name text).

NAME_MAP = {  # abbrev (lowercase) -> lowercase city/name fragment, for Odds API team matching
    "tor": "toronto", "fla": "florida", "bos": "boston", "buf": "buffalo",
    "mtl": "montreal", "ott": "ottawa", "det": "detroit", "tbl": "tampa",
    "car": "carolina", "nyr": "new york rangers", "nyi": "new york islanders",
    "njd": "new jersey", "phi": "philadelphia", "pit": "pittsburgh",
    "wsh": "washington", "cbj": "columbus", "chi": "chicago",
    "nsh": "nashville", "stl": "st. louis", "min": "minnesota",
    "wpg": "winnipeg", "col": "colorado", "uta": "utah", "cgy": "calgary",
    "edm": "edmonton", "van": "vancouver", "sea": "seattle",
    "lak": "los angeles", "ana": "anaheim", "sjs": "san jose",
    "vgk": "vegas", "dal": "dallas",
}

FULL_NAMES = {
    "TOR": "Toronto Maple Leafs", "FLA": "Florida Panthers", "BOS": "Boston Bruins",
    "BUF": "Buffalo Sabres", "MTL": "Montréal Canadiens", "OTT": "Ottawa Senators",
    "DET": "Detroit Red Wings", "TBL": "Tampa Bay Lightning", "CAR": "Carolina Hurricanes",
    "NYR": "New York Rangers", "NYI": "New York Islanders", "NJD": "New Jersey Devils",
    "PHI": "Philadelphia Flyers", "PIT": "Pittsburgh Penguins", "WSH": "Washington Capitals",
    "CBJ": "Columbus Blue Jackets", "CHI": "Chicago Blackhawks", "NSH": "Nashville Predators",
    "STL": "St. Louis Blues", "MIN": "Minnesota Wild", "WPG": "Winnipeg Jets",
    "COL": "Colorado Avalanche", "UTA": "Utah Mammoth", "CGY": "Calgary Flames",
    "EDM": "Edmonton Oilers", "VAN": "Vancouver Canucks", "SEA": "Seattle Kraken",
    "LAK": "Los Angeles Kings", "ANA": "Anaheim Ducks", "SJS": "San Jose Sharks",
    "VGK": "Vegas Golden Knights", "DAL": "Dallas Stars",
}

CITY_NAMES = {
    "TOR": "Toronto", "FLA": "Florida", "BOS": "Boston", "BUF": "Buffalo",
    "MTL": "Montréal", "OTT": "Ottawa", "DET": "Detroit", "TBL": "Tampa Bay",
    "CAR": "Carolina", "NYR": "New York", "NYI": "New York", "NJD": "New Jersey",
    "PHI": "Philadelphia", "PIT": "Pittsburgh", "WSH": "Washington", "CBJ": "Columbus",
    "CHI": "Chicago", "NSH": "Nashville", "STL": "St. Louis", "MIN": "Minnesota",
    "WPG": "Winnipeg", "COL": "Colorado", "UTA": "Utah", "CGY": "Calgary",
    "EDM": "Edmonton", "VAN": "Vancouver", "SEA": "Seattle", "LAK": "Los Angeles",
    "ANA": "Anaheim", "SJS": "San Jose", "VGK": "Vegas", "DAL": "Dallas",
}

TEAM_NAMES = {
    "TOR": "Maple Leafs", "FLA": "Panthers", "BOS": "Bruins", "BUF": "Sabres",
    "MTL": "Canadiens", "OTT": "Senators", "DET": "Red Wings", "TBL": "Lightning",
    "CAR": "Hurricanes", "NYR": "Rangers", "NYI": "Islanders", "NJD": "Devils",
    "PHI": "Flyers", "PIT": "Penguins", "WSH": "Capitals", "CBJ": "Blue Jackets",
    "CHI": "Blackhawks", "NSH": "Predators", "STL": "Blues", "MIN": "Wild",
    "WPG": "Jets", "COL": "Avalanche", "UTA": "Mammoth", "CGY": "Flames",
    "EDM": "Oilers", "VAN": "Canucks", "SEA": "Kraken", "LAK": "Kings",
    "ANA": "Ducks", "SJS": "Sharks", "VGK": "Golden Knights", "DAL": "Stars",
}
