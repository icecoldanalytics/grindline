"""
Shared settings for every Grindline job, in one place.

Today these values are copied into many scripts, and the copies already
disagree: update_roi.py still has SEASON = "2025-26" (so roi.json reports
last season), while five other scripts have "20262027". Scripts should read
them from here instead. Later this becomes the `settings` table.

Season rollover: change the SEASON block below once a year. For a one-off
run, the season can also be overridden with environment variables
(GRINDLINE_SEASON, GRINDLINE_SEASON_START, GRINDLINE_SEASON_END).

Secrets are never stored here. secret() reads them from the environment
(GitHub Actions secrets) when a job needs them.
"""
from __future__ import annotations

import os
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

# --- Season -----------------------------------------------------------------
# NHL season id ("20262027"), the label pages show ("2026-27"), and the
# regular-season dates. Used by build_player_hub, build_schedule_analysis,
# build_season_board, update_fantasy and update_roi.
SEASON = os.environ.get("GRINDLINE_SEASON", "20262027")
SEASON_START = os.environ.get("GRINDLINE_SEASON_START", "2026-09-29")
SEASON_END = os.environ.get("GRINDLINE_SEASON_END", "2027-04-10")
# Regular-season games per team (84 from 2026-27; it was 82). fetch_data
# fails the games dataset if any team's schedule has a different count.
REGULAR_SEASON_GAMES = int(os.environ.get("GRINDLINE_REGULAR_SEASON_GAMES", "84"))


def season_label(season_id: str = SEASON) -> str:
    """"20262027" -> "2026-27"."""
    return f"{season_id[:4]}-{season_id[6:]}"


def prior_seasons(count: int = 2, season_id: str = SEASON) -> list:
    """The `count` seasons before `season_id`, newest first: ["20252026", "20242025"]."""
    start = int(season_id[:4])
    return [f"{start - i}{start - i + 1}" for i in range(1, count + 1)]


SEASON_LABEL = season_label(SEASON)
PRIOR_SEASONS = prior_seasons(2)

REGULAR_SEASON = 2      # NHL gameType / gameTypeId
PRESEASON = 1
PLAYOFFS = 3

# Finding #37: a game whose NHL gameScheduleState is one of these did not
# happen on its listed date (postponed / cancelled / suspended), so it must
# not count toward rest-day or back-to-back counting even though it's listed
# like a normal game. "OK" (or None on older data) is a normal game.
POSTPONED_SCHEDULE_STATES = frozenset({"PPD", "CNCL", "SUSP"})

# Finding #38: how many days back the rest-day lookback scans to find a
# team's previous game. ONE value for every rest-day counter (capture_signals
# and build_season_board), so they can't disagree the way LOOKBACK_DAYS (10/12)
# and MAX_LOOKBACK (20) did - which skipped a home team returning from a long
# break (e.g. the ~22-day Feb 2026 Olympic break) instead of reading it as
# "rested". 30 covers any realistic mid-season gap with margin; a team still
# unfound after this many days (a season's first game) is correctly treated as
# having no rest history. The signal only needs B2B(1) / exactly-2 / rested(>=2)
# apart, so the exact count past ~4 days never matters.
REST_LOOKBACK_DAYS = 30

# --- Time zones ---------------------------------------------------------------
# SITE_TZ: the "today" the site and emails use. Alberta has been on permanent
# UTC-6 since 2026-11-01, so this is a fixed offset rather than
# ZoneInfo("America/Edmonton"): time zone databases older than that change
# (pytz and tzdata 2024 on a local machine, possibly a runner image) still
# give UTC-7 in winter, which put "today" a day early in a local test.
# Note: wrong by one hour for winter dates BEFORE 2026-11-01 (old backfills).
SITE_TZ = timezone(timedelta(hours=-6), "MT")
# NHL_TZ: the NHL's own calendar date for a game. US Eastern rules are
# unchanged, so the time zone database is fine here.
NHL_TZ = ZoneInfo("America/New_York")

# --- The Odds API -------------------------------------------------------------
ODDS_REGIONS = "us"
# Books shown on the ticker and dashboard. Pinnacle is not returned for NHL on
# this plan, so asking for it (as daily_email.py does) has no effect.
BOOKMAKERS = ("draftkings", "fanduel", "betmgm")
PROP_MARKETS = (
    "player_goal_scorer_anytime",
    "player_shots_on_goal",
    "player_points",
    "player_assists",
)
# Alert when remaining credits fall below this (see odds_h2h.usage()).
ODDS_CREDITS_ALERT_BELOW = 500

# --- Anthropic (Fantasy Picks) -----------------------------------------------
# Same model and limits update_fantasy.py uses today.
FANTASY_MODEL = "claude-sonnet-5"
FANTASY_MAX_TOKENS = 16000   # finding #22: was 8000; raised to reduce max_tokens cut-offs (Oct 22 / Nov 7)
FANTASY_TIMEOUT_SECONDS = 180.0

# --- Injuries -----------------------------------------------------------------
# ESPN statuses that put a player on the scratched list. Day-To-Day is
# left out because those players often play.
INJURY_OUT_STATUSES = ("Injured Reserve", "Out")

# --- Fetch defaults (used by api_fetch.transport) -----------------------------
HTTP_TIMEOUT_SECONDS = 15
HTTP_MAX_RETRIES = 6
HTTP_BASE_DELAY_SECONDS = 2.0   # doubles each retry, plus up to 0.5s jitter
NHL_REQUEST_GAP_SECONDS = 0.6   # pause between per-team NHL calls
# fetch_data.py tries a failed strict dataset once more after this pause.
DATASET_RETRY_DELAY_SECONDS = float(os.environ.get("GRINDLINE_DATASET_RETRY_DELAY_SECONDS", "600"))

# A per-team build stops instead of publishing when fewer than this many
# of the 32 teams fetched (build_player_hub, build_schedule_analysis).
TEAM_COVERAGE_FLOOR = 24

# How fresh a saved data/raw file must be for a prod script to use it;
# otherwise the script keeps its previous output and exits 1. The daily
# builders read this morning's fetch (DAILY), while update_scores reads a
# live_scores file refetched minutes earlier (LIVE).
MAX_AGE_HOURS_DAILY = 6
MAX_AGE_MINUTES_LIVE = 20     # live-score runs are 15 minutes apart

# --- Failure alerts (monitor.py) ---------------------------------------------
# Where a failed build or a stale-data heartbeat sends its Brevo email.
# ALERT_TO is a comma-separated env var so the recipient isn't committed to a
# public repo; the Brevo key is read from BREVO_API_KEY like everywhere else.
# `or`, not a .get() default: a workflow that passes an unset GitHub secret sets
# the variable to "" (present but empty), which a .get() default would keep.
ALERT_TO = [e.strip() for e in
            (os.environ.get("GRINDLINE_ALERT_TO") or "hello@grindline.ca").split(",") if e.strip()]
ALERT_SENDER_NAME = "Grindline Monitor"
ALERT_SENDER_EMAIL = os.environ.get("GRINDLINE_ALERT_FROM", "hello@grindline.ca")
# The heartbeat flags the daily data as missing/stale if the newest data/raw
# file is older than this many hours when the heartbeat runs.
HEARTBEAT_MAX_AGE_HOURS = float(os.environ.get("GRINDLINE_HEARTBEAT_MAX_AGE_HOURS", "9"))

# --- Site and data files -----------------------------------------------------
SITE_DATA_URL = "https://grindline.ca/data"
DATA_DIR = "data"

DATA_FILES = {
    "scratches": "scratches.json",
    "ticker": "ticker.json",
    "dashboard": "dashboard.json",
    "roi": "roi.json",
    "signal_log": "signal_log.json",
    "emerging_edge_log": "emerging_edge_log.json",
    "missed_candidates": "missed_candidates.json",  # finding #19: candidates captured with no price, for later backfill
    "goalie_starts_live_cache": "goalie_starts_live_cache.json",
    "fantasy": "fantasy.json",
    "prop_log": "prop_log.json",
    "prop_roi": "prop_roi.json",
    "scores": "scores.json",
    "schedule_analysis": "schedule_analysis.json",
    "season_board": "season_board.json",
    "player_hub": "player_hub.json",
    "player_prior_seasons_cache": "player_prior_seasons_cache.json",
}


def data_path(name: str) -> str:
    """Repository path for a data file, e.g. data_path("scratches") -> "data/scratches.json"."""
    return os.path.join(DATA_DIR, DATA_FILES[name])


# --- Secrets -----------------------------------------------------------------
SECRET_NAMES = (
    "ODDS_API_KEY",
    "ANTHROPIC_API_KEY",
    "BREVO_API_KEY",
    "BREVO_LIST_ID",
    "SUPABASE_URL",
    "SUPABASE_SERVICE_ROLE_KEY",
)


def secret(name: str, required: bool = False) -> str:
    """Read a secret from the environment. Returns "" when unset, or stops
    the job with a clear message when required=True. Never prints the value."""
    value = os.environ.get(name, "").strip()
    if required and not value:
        raise SystemExit(f"Missing required secret {name}")
    return value
