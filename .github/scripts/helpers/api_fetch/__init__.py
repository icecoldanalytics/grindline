"""
api_fetch: one module per outside data source used by the Grindline workflows.

Each module only fetches and parses. Saving, fallbacks and abort rules stay
in the calling job. All modules share transport for retry and error capture
and teams for team reference data.

Every fetch returns a transport.FetchResult:
  result.ok       True only when the call worked and the answer had the expected shape
  result.data     the parsed answer ([] / {} when empty, None when the fetch failed)
  result.error    short reason on failure; result.error_body keeps the service's reply
  result.error_record()  row for the planned api_errors table

Shared:
  settings            season, time zones, bookmakers, model, paths, secrets
  transport           GET/POST with retry; FetchResult
  teams               NHL team abbreviations, ESPN code mapping

Injuries:
  injuries            ESPN NHL injury feed (one call, whole league)

NHL:
  nhl_schedule        schedule/{date}
  nhl_scores          score/{date}
  nhl_boxscore        gamecenter/{id}/boxscore, starting goalie rule
  nhl_club_schedule   club-schedule-season/{team}/{season}
  nhl_club_stats      club-stats/{team}/now
  nhl_roster          roster/{team}/current
  nhl_player          player/{id}/game-log, player/{id}/landing
  nhl_stats           stats REST: team/summary, skater/realtime

Odds and AI:
  odds_h2h            The Odds API moneyline, credit headers
  odds_props          The Odds API events and per-event prop markets
  anthropic_messages  Anthropic Messages API (official SDK)

Emailer:
  brevo               list contacts, send email (never retried)
  supabase_rest       roster_players, profiles, auth admin users
  grindline_data      grindline.ca/data/*.json with freshness checks
"""
