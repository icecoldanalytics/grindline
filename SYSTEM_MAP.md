# Grindline — System Map

*Last verified: 2026-12-14, against the `api-fetch-migration` branch of both repos. All times in Mountain Time (MT, Alberta, UTC−6).*

## 1. What it is

Grindline is an NHL betting-and-fantasy analytics site (grindline.ca). A daily
pipeline fetches NHL + odds data, computes betting signals and fantasy
projections, publishes them as JSON the website renders, and emails subscribers.
Two repos, both public:

- **`grindline`** — the data pipeline + the website (static HTML + committed
  `data/*.json`).
- **`icecoldanalytics-emailer`** — the three subscriber email jobs. Reads
  grindline's data; never fetches sports data itself.

## 2. The core principle: fetch-once

`fetch_data.py` is the **only** script that calls an external sports API (NHL +
The Odds API + ESPN injuries). It writes enveloped raw files to
`grindline/data/raw/*.json`. Every other script reads those files and **aborts
(keeps its previous output) if the data is missing, stale, or for the wrong
date** — so a failed fetch never produces wrong or empty output. The emailer
reads the same files via a CI checkout, so the emails and the site can never
disagree.

## 3. grindline — data pipeline (3 active workflows)

| Workflow | Schedule (MT) | Runs | Purpose |
|---|---|---|---|
| **Daily Build** (`daily-build.yml`) | **05:55 daily** | `fetch_data` → ticker → dashboard → roi → capture_signals → schedule_analysis → season_board → player_hub → **fantasy (Claude)** → prop_roi → freshness check | The main daily rebuild. Each step `continue-on-error`; one commit of all `data/`; final step fails the run + alerts if any step failed. |
| **Update Live Scores** (`update-scores.yml`) | **every 15 min** | `fetch_data live_scores` → `update_scores` | Live/final scores during games. Commits only `scores.json` + error log. |
| **Data Heartbeat** (`heartbeat.yml`) | **09:00 daily** | `monitor.py heartbeat` | Read-only watchdog: alerts if `data/raw` is missing or stale. |

**Scheduling note:** The Daily Build and Live Scores are triggered externally by
**cron-job.org** (GitHub's own scheduler ran this repo 3–5h late, so it isn't
used for them). The **Heartbeat** runs on GitHub's own `schedule:` cron —
deliberately a *different* trigger than the jobs it watches, so the watchdog and
cron-job.org can't fail together. *(Heartbeat's cron is written as `15:00 UTC`
in the workflow file because GitHub cron is UTC-only; that is 09:00 MT.)*

**Key outputs** (`grindline/data/*.json`, committed and served at
grindline.ca/data/): `dashboard.json` (tonight's slate + Rest Edge signals),
`ticker.json`, `roi.json` (Rest Edge record + backfilled/live split),
`fantasy.json` (goalie starts + props, from Claude), `player_hub.json`
(per-player 3-season stats, injuries, weekly games), `season_board.json`,
`schedule_analysis.json`, `prop_roi.json`, `scores.json`.

## 4. The website

Static HTML in `grindline/` (`betting.html`, `fantasy.html`, `index.html`, …).
Pages fetch the committed `data/*.json` at load time. No server — the daily
commit *is* the publish.

## 5. icecoldanalytics-emailer — 3 email jobs

All three check out grindline's repo (`GRINDLINE_DIR`) and read its
already-published data. **Currently all crons are disabled** (manual
`workflow_dispatch` only) and the checkout is **pinned to grindline's
`api-fetch-migration` branch** until that merges.

| Email | Workflow | Intended schedule (MT) | Entry | Audience | Content |
|---|---|---|---|---|---|
| **Rest Edge / NHL Edge Report** | `daily_email.yml` | **08:00 daily** | `daily_email.py` (`EMAIL_MODE=rest_edge`) | Brevo broadcast list | Tonight's slate, Rest Edge signal if it fired, props, last night's graded results, Emerging Edge backtest |
| **Fantasy Picks** | `fantasy_email.yml` | **11:30 daily** | `daily_email.py` (`EMAIL_MODE=fantasy`) | Brevo paid list | Goalie starts + Season Board link (runs after grindline writes `fantasy.json`) |
| **GM Report** | `gm_report.yml` | **08:00 Sundays** | `gm_report.py` | Per-subscriber (transactional) | Personalized weekly fantasy-roster report: each user's roster joined against `player_hub.json`, weekly summary, streaming candidates, injuries |

*(The workflow files write these crons in UTC — 14:00 / 17:30 / Sun 14:00 —
because GitHub cron is UTC-only; shown here in MT.)* Sends go through **Brevo**
from `hello@grindline.ca`. Rest Edge & Fantasy use batched BCC (50/batch); GM
Report is one transactional send per subscriber.

## 6. External dependencies

| Service | Used by | For |
|---|---|---|
| **NHL API** | `fetch_data` | schedules, scores, boxscores, rosters, player/team stats |
| **The Odds API** | `fetch_data` | moneylines + player props (props cost ~3–4 credits per game, per run) |
| **ESPN** | `fetch_data` | injuries feed |
| **Anthropic (Claude)** | `update_fantasy` | goalie-start + prop generation |
| **Brevo** | emailer + `monitor` alerts | subscriber email + ops alerts |
| **Supabase** | `gm_report` | subscriber fantasy rosters + opt-ins + emails |
| **Stripe** | `grindline/supabase/functions/stripe-webhook` | subscription billing → Brevo list membership |

## 7. Secrets (GitHub Actions)

- **grindline:** `ODDS_API_KEY`, `ANTHROPIC_API_KEY`; optional `BREVO_API_KEY` +
  `GRINDLINE_ALERT_TO` (ops alerts; alert address defaults to
  `hello@grindline.ca`).
- **emailer:** `BREVO_API_KEY`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`.

## 8. Monitoring & alerts

`monitor.py` sends Brevo ops alerts to `hello@grindline.ca` (override with the
`GRINDLINE_ALERT_TO` secret) for: any Daily Build
step failure, a failed or timed-out Live Scores or email run (the emailer
workflows call the same script), low Odds-API credits, and heartbeat NO-DATA /
STALE (judged by the `fetched_at` inside each raw file). Subject prefix
`Grindline:`.

---

*Maintenance note: the email send times (08:00 / 11:30 MT, Sun 08:00) are the MT
conversions of the commented-out UTC crons in the currently-disabled emailer
workflows. Confirm they are the intended times before re-enabling the crons.*
