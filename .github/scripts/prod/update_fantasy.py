#!/usr/bin/env python3
"""
Generates data/fantasy.json with AI-powered fantasy picks.

The only API call is Anthropic (two prompts). Everything else is read from
files already on disk:
  data/dashboard.json          - tonight's games (written by update_dashboard.py)
  data/raw/rosters.json        - current rosters           } fetched by
  data/raw/player_stats.json   - season stats              } fetch_data.py
  data/raw/injuries.json       - scratches (IR / Out)      }
  data/raw/odds_props.json     - tonight's prop lines      }

dashboard.json must be today's, and rosters/player_stats/injuries must be for
today and less than MAX_AGE_HOURS old - otherwise nothing is written and the
script exits 1. odds_props is not strict: if it is missing or stale the props
section says "unavailable" and the goalie starts are still written
(fetch_data.py logs the failed fetch itself in data/raw/error_log.json).
"""

import os
import json
import random
import sys
import time

import _paths  # noqa: F401  (puts helpers/ on the import path)
import raw_store, settings
from io_utils import atomic_write_json
from names import normalize_name
from api_fetch import anthropic_messages, injuries

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
DASHBOARD_PATH = settings.data_path("dashboard")
FANTASY_PATH = settings.data_path("fantasy")
PROP_LOG_PATH = settings.data_path("prop_log")
SEASON = settings.SEASON
MAX_AGE_HOURS = settings.MAX_AGE_HOURS_DAILY


def load_dashboard(today):
    """dashboard.json, which must have been built today - an old one would
    make the picks for an old slate."""
    try:
        with open(DASHBOARD_PATH, encoding="utf-8") as f:
            dashboard = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"ABORTING: {DASHBOARD_PATH} unreadable ({e}). Keeping the previous {FANTASY_PATH}.")
        sys.exit(1)
    if dashboard.get("date") != today:
        print(f"ABORTING: {DASHBOARD_PATH} is for {dashboard.get('date')}, expected {today} - "
              f"did update_dashboard.py run? Keeping the previous {FANTASY_PATH}.")
        sys.exit(1)
    return dashboard


def load_scratches(today):
    """Names of players ESPN lists as Injured Reserve or Out (replaces the
    old data/scratches.json, which fetch_injuries.py no longer writes)."""
    players = injuries.scratched(injuries.players_from_raw(
        raw_store.load_or_abort("injuries", today, keeping=f"Keeping the previous {FANTASY_PATH}.")))
    print(f"Scratches loaded: {len(players)} players ({', '.join(settings.INJURY_OUT_STATUSES)})")
    return [p.player for p in players]


def season_stats(stats_raw):
    """({"skaters": {pid: row}, "goalies": {pid: row}}, stat_season) - this
    season's stats once it has any, otherwise last season's, labelled so
    a last-season number is never shown as current form."""
    current = stats_raw.get(SEASON) or {}
    if current.get("skaters") or current.get("goalies"):
        return current, "current"
    return stats_raw[settings.PRIOR_SEASONS[0]], "last_season"


def toi_by_name_map(stats):
    """{normalized skater name -> timeOnIcePerGame (seconds)} for ranking the
    prop shortlist (Finding #6). Built from the same season_stats() dict the
    picks already use, keyed by normalize_name so it matches the odds feed's
    player spelling (accents folded). Goalies excluded - the prop markets
    here are skater markets."""
    out = {}
    for row in (stats.get("skaters") or {}).values():
        name = row.get("skaterFullName")
        toi = row.get("timeOnIcePerGame")
        if name and toi is not None:
            out[normalize_name(name)] = toi
    return out


def roster_with_stats(team, rosters_raw, stats, stat_season):
    """Same shape the old roster_stats.roster_with_stats() returned:
    {playerId: {first_name, last_name, position, group, stats, stat_season}},
    with stats in the club-stats field names the code below reads. None if
    the team is not in rosters.json.

    Stats are the league stats (player_stats.json) joined by playerId. For
    a player traded this season they are his totals for all his teams this
    season; club-stats/{team}/now (used before) counted only his games for
    this team."""
    roster = rosters_raw.get(team)
    if roster is None:
        return None
    out = {}
    for pid, p in roster.items():
        row = stats["goalies" if p["group"] == "goalies" else "skaters"].get(str(pid))
        s = None
        if row is not None and p["group"] == "goalies":
            s = {"gamesPlayed": row.get("gamesPlayed") or 0,
                 "gamesStarted": row.get("gamesStarted") or 0,
                 "savePercentage": row.get("savePct") or 0,
                 "goalsAgainstAverage": row.get("goalsAgainstAverage") or 0}
        elif row is not None:
            s = {"gamesPlayed": row.get("gamesPlayed") or 0,
                 "points": row.get("points") or 0,
                 "goals": row.get("goals") or 0,
                 "shots": row.get("shots") or 0,
                 "avgTimeOnIcePerGame": row.get("timeOnIcePerGame") or 0}
        out[pid] = {"first_name": p["first_name"], "last_name": p["last_name"],
                    "position": p["position"], "group": p["group"],
                    "stats": s, "stat_season": stat_season if s else None}
    return out


def fetch_rosters(games, rosters_raw, stats_raw):
    """Real current-roster players only (rosters.json), with their season
    stats joined by playerId (player_stats.json).

    A roster player with no stats entry (new signing, rookie - nothing to
    ground a pick in) is left out of the context entirely rather than
    included with invented numbers. Every included player's stat line is
    labeled "last season" whenever that's genuinely what it is (the
    current season hasn't started yet) - never presented to the model as
    current form.

    Returns (rosters, failed_teams) - failed_teams lists every playing
    team missing from rosters.json; main() stops if there are any.
    """
    stats, stat_season = season_stats(stats_raw)
    rosters = {}
    failed_teams = []
    for g in games:
        for team in [g["away"], g["home"]]:
            if team in rosters:
                continue
            try:
                team_roster = roster_with_stats(team, rosters_raw, stats, stat_season)
                if team_roster is None:
                    raise RuntimeError("team not in data/raw/rosters.json")

                # Finding #67: rank skaters by ice time per game before the cut
                # below, so the top-N shown to the model are the team's actual
                # top skaters, not arbitrary roster/dict order. (The 40%
                # games-played "likely injured" skip was removed here: it is a
                # crude proxy now that ESPN scratches/injuries are filtered
                # separately (#32), and it could wrongly drop a real low-GP
                # player. Scratches are still filtered downstream in
                # build_game_context.)
                scored_skaters = []
                for v in team_roster.values():
                    if v["group"] == "goalies":
                        continue
                    s = v["stats"]
                    if s is None:
                        continue  # on roster, no stats to ground a pick in - not invented
                    fn, ln, pos = v["first_name"], v["last_name"], v["position"]
                    gp = s.get("gamesPlayed", 0)
                    pts = s.get("points", 0)
                    goals = s.get("goals", 0)
                    shots = s.get("shots", 0)
                    toi_secs = s.get("avgTimeOnIcePerGame", 0) or 0
                    toi = round(toi_secs / 60, 1)
                    season_note = " — last season" if v["stat_season"] == "last_season" else ""
                    scored_skaters.append(
                        (toi_secs, f"{fn} {ln} ({pos}, {gp}GP, {goals}G {pts}PTS, {shots}SOG, {toi}min TOI{season_note})")
                    )
                # Most ice time first; name as a stable tiebreaker.
                scored_skaters.sort(key=lambda t: (-t[0], t[1]))
                skaters = [entry for _, entry in scored_skaters]

                goalies = []
                for v in team_roster.values():
                    if v["group"] != "goalies":
                        continue
                    s = v["stats"]
                    if s is None:
                        continue
                    fn, ln = v["first_name"], v["last_name"]
                    gp = s.get("gamesPlayed", 0)
                    gs = s.get("gamesStarted", 0)
                    sv = round(s.get("savePercentage", 0), 3)
                    gaa = round(s.get("goalsAgainstAverage", 0), 2)
                    season_note = " — last season" if v["stat_season"] == "last_season" else ""
                    goalies.append(f"{fn} {ln} ({gp}GP, {gs}GS, .{str(sv)[2:]} SV%, {gaa} GAA{season_note})")

                rosters[team] = {"skaters": skaters[:20], "goalies": goalies}
                print(f"Roster loaded: {team} - {len(skaters)} active skaters, {len(goalies)} goalies")
            except Exception as e:
                print(f"Roster error for {team}: {e}")
                rosters[team] = {"skaters": [], "goalies": []}
                failed_teams.append(team)
    if failed_teams:
        print(f"  WARNING: no roster for {len(failed_teams)} team(s): {', '.join(failed_teams)}")
    return rosters, failed_teams


def parse_roster_name(entry):
    """Pull the name off a roster string built by fetch_rosters().

    Entries look like "Connor McDavid (C, 82GP, 48G 138PTS, 306SOG, 23.0min TOI)"
    for skaters and "Stuart Skinner (23GP, 23GS, .891 SV%, 2.83 GAA)" for
    goalies, so the name is everything before the first " (".
    """
    return entry.split(" (", 1)[0].strip()


def build_roster_name_set(rosters):
    """Every skater and goalie currently on a fetched roster, normalized."""
    names = set()
    for team in rosters.values():
        for entry in team.get("skaters", []) + team.get("goalies", []):
            normalized = normalize_name(parse_roster_name(entry))
            if normalized:
                names.add(normalized)
    return names


def validate_players(section, key, valid_names, label):
    """Drop entries naming a player who is not in valid_names.

    The model is told to use only the listed players, but it can still fall back
    on training data. Anything it invents gets removed here rather than shipped.
    """
    if not section or not valid_names:
        return section
    entries = section.get(key)
    if not isinstance(entries, list):
        return section

    kept, dropped = [], []
    for entry in entries:
        if not isinstance(entry, dict):
            dropped.append(str(entry))
            continue
        name = entry.get("player") or entry.get("name") or ""
        if normalize_name(name) in valid_names:
            kept.append(entry)
        else:
            dropped.append(name or str(entry))

    if dropped:
        print(f"{label}: dropped {len(dropped)} of {len(entries)} - not on any fetched roster:")
        for name in dropped:
            print(f"  - {name}")
    else:
        print(f"{label}: all {len(entries)} entries verified against rosters")

    section[key] = kept
    return section


CLAUDE_JSON_ATTEMPTS = 3   # finding #22: retry a cut-off / unparseable reply


def call_claude(prompt):
    """Parsed JSON reply, or None.

    anthropic_messages.create_message already retries transport failures
    (timeouts, connection errors, 429, 5xx) inside the SDK. What it does NOT
    retry is a successful HTTP call whose *content* is unusable: a reply cut
    off at max_tokens, or text that isn't valid JSON (finding #22 - Oct 22 and
    Nov 7 were cut-off JSON). Those are transient too (a fresh generation
    usually completes), so retry them here, up to CLAUDE_JSON_ATTEMPTS.

    stop_reason and request_id are logged on every failure so a cut-off's
    cause can be confirmed from the run log (the finding notes stop_reason
    'isn't logged', so a cut-off couldn't be told from invalid JSON)."""
    for attempt in range(1, CLAUDE_JSON_ATTEMPTS + 1):
        result = anthropic_messages.create_message(ANTHROPIC_API_KEY, prompt)
        stop_reason = result.meta.get("stop_reason")
        request_id = result.meta.get("request_id")
        tail = f" [stop_reason={stop_reason} request_id={request_id}]"

        if not result.ok:
            print(f"Claude API error (attempt {attempt}/{CLAUDE_JSON_ATTEMPTS}): {result.error}"
                  + (f" - {result.error_body}" if result.error_body else "") + tail)
            # A cut-off (max_tokens) is worth another generation; a refusal or
            # a hard HTTP error (auth, quota, bad request) will not fix itself,
            # so don't burn more calls on it.
            if stop_reason == "max_tokens":
                continue
            return None

        text = anthropic_messages.strip_code_fence(result.data)
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            print(f"Claude returned unparseable JSON (attempt {attempt}/"
                  f"{CLAUDE_JSON_ATTEMPTS}): {e}{tail}\n--- raw text ---\n{text}")
            continue

    print(f"Claude: giving up after {CLAUDE_JSON_ATTEMPTS} attempt(s) - no usable JSON reply")
    return None


def b2b_rest_note(g):
    """Finding #53: describe each team's actual rest/back-to-back from the
    dashboard's own away_b2b/home_b2b flags, NOT from whether a signal fired.
    A signal only fires on a specific rest combo (away B2B + home rested exactly
    2 days), so keying the note off the signal hid every OTHER back-to-back -
    e.g. an away goalie on a B2B against a 3-days-rested home team got no note
    at all, though the prompt says to hard-avoid B2B away goalies. Returns ''
    when neither team is on a back-to-back."""
    away, home = g["away"], g["home"]
    parts = []
    if g.get("away_b2b"):
        parts.append(f"{away} (away) on a back-to-back")
    if g.get("home_b2b"):
        parts.append(f"{home} (home) on a back-to-back")
    if not parts:
        return ""
    note = "; ".join(parts)
    home_rest = g.get("home_rest")
    if g.get("away_b2b") and not g.get("home_b2b") and isinstance(home_rest, int):
        note += f"; {home} rested {home_rest} day" + ("s" if home_rest != 1 else "")
    return note


def build_game_context(dashboard, rosters, scratches=None):
    scratches = scratches or []
    games = dashboard.get("games_tonight", [])
    if not games:
        return "No games tonight.", []
    lines = []
    for g in games:
        note = b2b_rest_note(g)
        signal_note = f" [{note}]" if note else ""
        odds_note = ""
        if g.get("away_ml") and g.get("home_ml"):
            odds_note = f" | ML: {g['away']} {g['away_ml']} / {g['home']} {g['home_ml']}"
        lines.append(f"- {g['away']} @ {g['home']} - {g['time_et']}{odds_note}{signal_note}")
        scratch_keys = {normalize_name(sc) for sc in scratches if normalize_name(sc)}
        for team in (g["away"], g["home"]):
            if team in rosters and rosters[team]["skaters"]:
                # Match on the parsed name only - matching the whole roster
                # string would also test a scratch against the stat block.
                active_skaters = [s for s in rosters[team]["skaters"] if normalize_name(parse_roster_name(s)) not in scratch_keys]
                active_goalies = [s for s in rosters[team]["goalies"] if normalize_name(parse_roster_name(s)) not in scratch_keys]
                lines.append(f"  {team} skaters: {', '.join(active_skaters[:10])}")
                lines.append(f"  {team} goalies: {', '.join(active_goalies)}")
    return "\n".join(lines), games


def generate_goalie_starts(game_context, date_label, rosters, games, scratches=None):
    scratches = scratches or []
    # Drop goalies ESPN lists as IR/Out before they ever reach the prompt.
    # build_game_context does this for skaters; the goalie path did not,
    # which let injured goalies (e.g. Shesterkin on IR) be sent as a "Start".
    scratch_keys = {normalize_name(sc) for sc in scratches if normalize_name(sc)}

    def active_goalies(team):
        gs = rosters.get(team, {}).get("goalies", [])
        kept = [g for g in gs if normalize_name(parse_roster_name(g)) not in scratch_keys]
        return kept or ["Unknown"]

    goalie_lines = []
    for g in games:
        away = g["away"]
        home = g["home"]
        # Finding #53: from the real B2B flags, so EVERY B2B away goalie is
        # flagged (not only when a signal fired).
        rest_note = b2b_rest_note(g)

        away_goalies = active_goalies(away)
        home_goalies = active_goalies(home)
        goalie_lines.append(f"- {away} @ {home} - {g['time_et']}{' | ' + rest_note if rest_note else ''}")
        goalie_lines.append(f"  {away} goalies: {', '.join(away_goalies)}")
        goalie_lines.append(f"  {home} goalies: {', '.join(home_goalies)}")

    goalie_context = "\n".join(goalie_lines)

    prompt = (
        "You are an expert NHL fantasy hockey analyst. Today is " + date_label + ".\n\n"
        "Games tonight with each team's available (non-injured) roster goalies:\n"
        + goalie_context + "\n\n"
        "These are roster goalies with injured/scratched players removed - NOT a\n"
        "confirmed starter list. Use status/recommendation to express uncertainty.\n"
        "CRITICAL: Only use goalies listed above. Your training data is outdated.\n"
        "Do NOT output salaries or prices. You have no access to salary data.\n"
        "Copy sv_pct and gaa verbatim from the goalie line above. Never invent a number.\n"
        "If a goalie's stats are not shown above, use null for sv_pct and gaa.\n\n"
        "Respond ONLY with valid JSON, no markdown:\n"
        '{\n'
        '  "goalies": [\n'
        '    {\n'
        '      "name": "First Last",\n'
        '      "team": "ABBREV",\n'
        '      "opponent": "OPP",\n'
        '      "home_away": "home",\n'
        '      "sv_pct": ".921",\n'
        '      "gaa": "2.38",\n'
        '      "status": "projected",\n'
        '      "rest_note": "",\n'
        '      "recommendation": "start",\n'
        '      "rec_label": "Start"\n'
        '    }\n'
        '  ]\n'
        '}\n\n'
        'Status: "projected", "likely", "unknown", "b2b_away" (no confirmed-starter feed exists; never claim "confirmed")\n'
        'Recommendation: "start", "stream", "wait", "avoid"\n'
        'Rec label: "Start", "Stream", "Wait", "Avoid"\n'
        'List one goalie per team. Hard avoid B2B away goalies.'
    )
    return call_claude(prompt)


def load_props(today):
    """Tonight's prop outcomes from data/raw/odds_props.json - the same flat
    rows (player, market, book, side, line, price, game) the old per-event
    Odds API calls built. fetch_data.py already kept only events on the
    NHL's own (US/Eastern) game date, so a prop's logged date agrees with
    the NHL schedule update_prop_roi.py grades against.

    Not strict: a missing or stale file gives [] (the props section then
    says "unavailable") instead of stopping the goalie starts."""
    try:
        raw = raw_store.load("odds_props", for_date=today, max_age_hours=MAX_AGE_HOURS)
    except raw_store.RawDataError as e:
        print(f"WARNING: no prop lines - {e}")
        return []
    props = [p for event in raw["data"].values() for p in event["props"]]
    print(f"odds_props: fetched {raw['fetched_at']} - {len(raw['data'])} events tonight, "
          f"{len(props)} prop outcomes")
    return props


def build_prop_context(props, date_seed=None, per_market=15, toi_by_name=None, scratches=None):
    """Best available price per player/market/side, capped so the prompt stays sane.

    Confirmed live on a 28-event slate: sorting each market's candidates
    alphabetically by player name before truncating to per_market let a
    handful of games - whichever teams happened to have alphabetically-
    early surnames - dominate every market simultaneously, since the same
    star players repeat across markets (points/assists/shots/anytime-goal).
    One market's props ended up covering 7 of 28 games, and the SAME 7
    every time. Round-robining one player from each game in turn (before
    truncating) spreads the cap across games instead of names, so the
    model sees a representative slice of the slate rather than whichever
    games sort first.

    Which games get priority in that round-robin still depended on fetch
    order (events, in turn, come back from The Odds API in whatever order
    it returns them) - on a night with more than per_market games, the
    same early-order subset would still win every day. date_seed (the
    caller's "YYYY-MM-DD") shuffles the game order with a seed derived
    from the date: stable within a day (a same-day rerun or retry
    produces the same selection), different across days, so no game is
    permanently favoured by where the API happens to list it.

    Within each game the candidates are then ranked by a real measure
    instead of name (Finding #6): the alphabetical within-game sort used to
    make the round-robin always pick the name-first player per game, so most
    of the slate - every N-Z player - was never shown to the model. The
    ranking key is ice time per game (toi_by_name, from player_stats.json),
    with book count then best price as tie-breakers. Ice time ranks players
    by real usage; book count (how many books post the line) and price only
    separate players whose ice time ties or is unknown. A player with no TOI
    match (a mid-season call-up, or the odds feed's "(2004)" disambiguation
    suffix) sorts last rather than being promoted by a missing value. NOTE:
    this changes which props the model sees, so it changes the picks - it
    needs backtesting before it is trusted to hold the edge.
    """
    if not props:
        return ""
    toi_by_name = toi_by_name or {}
    # Finding #9: drop props for players ESPN lists as scratched/Out before
    # they can reach the shortlist. build_game_context filters scratches for
    # the goalie/skater context but never fed the prop path, so injured
    # players (e.g. Mantha, listed Out) were still published as prop picks.
    scratch_keys = {normalize_name(sc) for sc in (scratches or []) if normalize_name(sc)}
    best = {}
    n_books = {}
    skipped_scratched = set()
    for p in props:
        if normalize_name(p["player"]) in scratch_keys:
            skipped_scratched.add(p["player"])
            continue
        key = (p["player"], p["market"], p["side"], p["line"])
        # Each row is one book's price for this line, so the number of rows
        # sharing a key IS how many books post it - a liquidity/consensus
        # signal used as a tie-breaker below. Counted before the dedup
        # throws the duplicate rows away.
        n_books[key] = n_books.get(key, 0) + 1
        if key not in best or p["price"] > best[key]["price"]:
            best[key] = p
    for key, p in best.items():
        p["n_books"] = n_books[key]
    if skipped_scratched:
        print(f"  Props: dropped {len(skipped_scratched)} scratched player(s): "
              f"{', '.join(sorted(skipped_scratched))}")
    by_market = {}
    for p in best.values():
        by_market.setdefault(p["market"], []).append(p)
    lines = []
    for market, rows in sorted(by_market.items()):
        by_game = {}
        for p in rows:
            by_game.setdefault(p["game"], []).append(p)
        # Within each game, rank by a real measure instead of name (Finding
        # #6). Ice time per game desc (real usage); ties - and players with
        # no TOI match - broken by book count desc, then best price desc,
        # then name for determinism. A missing TOI sorts last (-1), never
        # ahead of a player with known ice time.
        def _rank(x):
            toi = toi_by_name.get(normalize_name(x["player"]))
            return (-(toi if toi is not None else -1.0),
                    -x["n_books"], -x["price"], x["player"])
        for game_rows in by_game.values():
            game_rows.sort(key=_rank)

        # Sort game keys themselves first so the shuffle below is applied
        # to a deterministic starting order - dict insertion order (fetch
        # order) would otherwise make the same date_seed produce a
        # different shuffle if events ever came back in a different order
        # for an unrelated reason (a retry, an API change).
        game_lists = [by_game[g] for g in sorted(by_game.keys())]
        random.Random(date_seed).shuffle(game_lists)

        selected = []
        i = 0
        while len(selected) < per_market and i < max((len(g) for g in game_lists), default=0):
            for g in game_lists:
                if i < len(g):
                    selected.append(g[i])
                    if len(selected) >= per_market:
                        break
            i += 1

        lines.append(f"{market}:")
        for p in selected:
            line_str = f" {p['line']}" if p["line"] is not None else ""
            price = f"+{p['price']}" if p["price"] > 0 else str(p["price"])
            lines.append(f"  - {p['player']} | {p['side']}{line_str} @ {price} ({p['book']}) | {p['game']}")
    return "\n".join(lines)


def generate_player_props(prop_context, date_label):
    if not prop_context:
        print("No prop lines available - skipping props section")
        return {"props": [], "note": "No prop markets posted yet for tonight's slate."}

    prompt = (
        "You are an expert NHL prop analyst. Today is " + date_label + ".\n\n"
        "REAL prop lines currently posted, best available price per player:\n"
        + prop_context + "\n\n"
        "Select the most attractive props from the list above.\n"
        "CRITICAL: use ONLY players, lines, prices and books shown above.\n"
        "Copy the line, odds and book verbatim. Never invent or adjust a number.\n"
        "If you cannot justify a pick from the data shown, return fewer picks.\n\n"
        "Respond ONLY with valid JSON, no markdown:\n"
        '{\n'
        '  "props": [\n'
        '    {\n'
        '      "player": "First Last",\n'
        '      "market": "player_shots_on_goal",\n'
        '      "line": "2.5",\n'
        '      "side": "Over",\n'
        '      "odds": "+135",\n'
        '      "book": "draftkings",\n'
        '      "game": "AWAY @ HOME",\n'
        '      "reason": "2 sentences grounded in usage, matchup or rest",\n'
        '      "confidence": "medium"\n'
        '    }\n'
        '  ]\n'
        '}\n\n'
        'Return 5-10 props. Confidence: "high", "medium", "low".'
    )
    return call_claude(prompt)


def _canon_line(v):
    """Canonicalize a prop line so the model's string ("2.5") matches the
    feed's float (2.5), and every form of "no line" matches the feed's None.
    Returns a float, or None for goal-scorer-style markets with no line.

    Any non-numeric line counts as "no line": the model writes the
    anytime-goal line in varying words ("Anytime", "N/A", ...) while the
    feed has None, and an exact-word list kept dropping real picks from
    prop_log as "no matching feed line". This can't create a false match -
    in the feed every over/under market has a numeric line and only the
    anytime-goal market has None, so a non-numeric line can only match an
    anytime-goal outcome for the same player, market and side."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def _fmt_american(price):
    """Format an American price int the way the log stores it: +175 / -110."""
    try:
        p = int(price)
    except (TypeError, ValueError):
        return str(price)
    return f"+{p}" if p > 0 else str(p)


def feed_price_book_map(raw_props):
    """{(normalized player, market, side, canon_line) -> {"price","book"}}
    built from the fetched odds feed, best (highest) price per key - the same
    best-price dedup build_prop_context uses. This is the AUTHORITATIVE source
    for a logged prop's line/price/book: the model only chooses WHICH line to
    back; its echoed numbers are never trusted (Finding #20). A prop whose
    key is absent here was not a real posted line and is dropped from the log."""
    best = {}
    for p in raw_props:
        if not p.get("player"):
            continue
        key = (normalize_name(p["player"]), p.get("market"),
               p.get("side"), _canon_line(p.get("line")))
        price = p.get("price")
        if key not in best or (price is not None and price > best[key]["price"]):
            best[key] = {"price": price, "book": p.get("book")}
    return best


def log_props(props, date_str, feed_map=None):
    """Appends today's real, validated props to data/prop_log.json as
    ungraded entries - the same append_to_props_log() call this replaced
    (imported from generate_real_props.py) required category/prop_type/
    pick/unit_size, fields that belong to generate_real_props.py's
    model-based prop schema, not this file's own generate_player_props()
    output (market/line/side/odds/book/confidence) - it would KeyError
    the moment any real props existed to log. This logs the schema this
    pipeline actually produces, following capture_signals.py's pattern:
    resumable (skips anything already logged today), atomic write,
    graded later by a separate script once the games complete.
    """
    log = {"schema": 1, "entries": []}
    if os.path.exists(PROP_LOG_PATH):
        with open(PROP_LOG_PATH, encoding="utf-8") as f:
            log = json.load(f)

    feed_map = feed_map or {}
    seen = {(e["date"], e["player"], e["market"], e["line"], e["side"]) for e in log["entries"]}

    added = 0
    dropped = 0
    for p in props:
        # Finding #20: never log the line/price/book the MODEL wrote. Look the
        # pick up in the fetched odds feed by (player, market, side, line) and
        # take the authoritative price and book from there. A pick that has no
        # matching real posted line is dropped rather than graded on invented
        # numbers. (The model still only ever sees real lines; this guards
        # against it mis-copying one.)
        fkey = (normalize_name(p.get("player") or ""), p.get("market"),
                p.get("side"), _canon_line(p.get("line")))
        feed = feed_map.get(fkey)
        if feed is None:
            dropped += 1
            print(f"  Dropped (no matching feed line): {p.get('player')} "
                  f"{p.get('market')} {p.get('side')} {p.get('line')}")
            continue

        key = (date_str, p.get("player"), p.get("market"), p.get("line"), p.get("side"))
        if key in seen:
            continue
        log["entries"].append({
            "date": date_str,
            "game": p.get("game"),
            "player": p.get("player"),
            "market": p.get("market"),
            "line": p.get("line"),
            "side": p.get("side"),
            "price": _fmt_american(feed["price"]),   # from feed, not model
            "book": feed["book"],                    # from feed, not model
            "graded": False,
            "actual_stat": None,
            "hit": None,
        })
        added += 1

    if added or dropped:
        if added:
            atomic_write_json(PROP_LOG_PATH, log)
        print(f"Logged {added} new props to {PROP_LOG_PATH} ({len(log['entries'])} total)"
              + (f"; dropped {dropped} with no matching feed line" if dropped else ""))
    else:
        print("No new props to log (already logged today, or none generated).")


def main():
    now = raw_store.site_now()
    # %-d isn't portable (glibc-only) - built from .day directly instead.
    date_label = f"{now:%A, %B} {now.day}, {now.year}"
    today = now.strftime("%Y-%m-%d")

    print(f"Generating fantasy.json for {today}")

    dashboard = load_dashboard(today)
    games = dashboard.get("games_tonight", [])

    if not games:
        print("No games tonight - skipping fantasy generation")
        return

    # Strict inputs: all must be today's and fresh, or nothing is written.
    keep = f"Keeping the previous {FANTASY_PATH}."
    rosters_raw = raw_store.load_or_abort("rosters", today, keeping=keep)
    stats_raw = raw_store.load_or_abort("player_stats", today, keeping=keep)
    scratches = load_scratches(today)

    print(f"Building rosters for {len(games)} games...")
    rosters, failed_teams = fetch_rosters(games, rosters_raw, stats_raw)

    if failed_teams:
        # rosters.json is checked team by team when it is fetched, so a
        # playing team missing from it is a real problem, not a quiet night -
        # stop (exit 1, a visible red X) rather than feed the model a slate
        # with a whole team missing.
        print(f"\nABORTING: no roster in data/raw/rosters.json for "
              f"{', '.join(sorted(failed_teams))}. Keeping the previous {FANTASY_PATH}.")
        sys.exit(1)

    game_context, games_list = build_game_context(dashboard, rosters, scratches)

    # value_plays generation was cut - nothing on the site displays it since
    # the Fantasy Picks page was retired in favor of the Season Board (its
    # Value Plays tab was never migrated, unlike Player Props). Was two
    # Claude calls plus a 60s rate-limit sleep for output nothing read.
    print("Generating goalie starts...")
    goalie_starts = generate_goalie_starts(game_context, date_label, rosters, games_list, scratches)

    if not goalie_starts:
        # sys.exit(1), not a plain return - same reasoning as the roster
        # abort above. A run that aborts before writing fantasy.json must
        # be visibly red, not indistinguishable from a normal exit; this
        # is what silently left fantasy.json on a two-week-old placeholder
        # (confirmed: Claude API 400s here weren't surfaced anywhere).
        # Checked BEFORE the rate-limit sleep and the props call: when the
        # goalie call already failed, there's nothing to pace against and
        # no point spending another call (or 60s) before aborting.
        print("Core sections failed - aborting")
        sys.exit(1)

    time.sleep(60)   # space the two Claude calls under the rate limit

    print("Loading real prop lines...")
    raw_props = load_props(today)
    # Ice-time map for ranking the prop shortlist (Finding #6), from the
    # same season stats the picks already use.
    prop_stats, _ = season_stats(stats_raw)
    toi_by_name = toi_by_name_map(prop_stats)
    prop_context = build_prop_context(raw_props, date_seed=today,
                                      toi_by_name=toi_by_name, scratches=scratches)

    print("Generating player props...")
    player_props = generate_player_props(prop_context, date_label)
    if not player_props:
        player_props = {"props": [], "note": "Prop generation unavailable."}

    roster_names = build_roster_name_set(rosters)
    goalie_starts = validate_players(goalie_starts, "goalies", roster_names, "Goalie starts")

    # Prop players come from the books, not from the model, so the prop feed is
    # authoritative for that section - a roster we truncated at 20 is not.
    prop_names = {normalize_name(p["player"]) for p in raw_props if p.get("player")}
    player_props = validate_players(player_props, "props", prop_names, "Player props")

    output = {
        "date": today,
        "date_label": date_label,
        "goalie_starts": goalie_starts,
        "player_props": player_props
    }

    # Finding #65: atomic write (temp + single rename, rolling .bak), matching
    # the prop-log writer just below and the other page writers - fantasy.json
    # can't be truncated by a mid-write kill.
    os.makedirs(settings.DATA_DIR, exist_ok=True)
    atomic_write_json(FANTASY_PATH, output)

    # Reconcile logged props against the fetched feed (Finding #20): the log's
    # line/price/book come from raw_props, not from whatever the model echoed.
    log_props(player_props.get("props", []), today, feed_map=feed_price_book_map(raw_props))

    n_goalies = len(goalie_starts.get("goalies", []))
    n_props = len(player_props.get("props", []))
    print(f"fantasy.json written - {n_goalies} goalies, {n_props} props")


if __name__ == "__main__":
    main()
