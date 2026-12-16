"""
Injuries: ESPN's NHL injury feed
  https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries

Replaces: fetch_injuries:57, which scraped one nhl.com page per team. On
2026-11-18 those pages existed for only 6 of 32 teams (the other 26 redirect
to a "not found" page with HTTP 200), and only Chicago's matched the parser,
so the live scratches.json listed 1 injured player for the whole league.

ESPN returns every team in one JSON call. A team with no injuries is left out
of the feed (Nashville on 2026-11-18), so "not listed" means "none listed".

Fetch and parse only. The caller decides what to save and when to stop.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable, Optional

from . import transport
import settings
from .teams import TEAMS, from_espn

SERVICE = "espn_injuries"
URL = "https://site.api.espn.com/apis/site/v2/sports/hockey/nhl/injuries"

# Statuses that mean the player will not play. Day-To-Day is left out:
# those players often do play. Pass `statuses` to change it.
OUT_STATUSES = settings.INJURY_OUT_STATUSES


@dataclass
class InjuredPlayer:
    team: str                      # NHL abbreviation
    player: str                    # full name, e.g. "Beckett Sennecke"
    position: str                  # "C", "LW", "RW", "D", "G"
    status: str                    # "Injured Reserve", "Out", "Day-To-Day", ...
    injury: str                    # body part or reason, e.g. "Upper Body", "Illness"
    return_date: Optional[str]     # ESPN's expected return date, YYYY-MM-DD
    updated: Optional[str]         # when ESPN last updated this entry (UTC)
    comment: str                   # ESPN's short note
    espn_player_id: Optional[str]


def _parse_player(entry: dict) -> Optional[InjuredPlayer]:
    athlete = entry.get("athlete") or {}
    name = athlete.get("displayName")
    team = (athlete.get("team") or {}).get("abbreviation")
    if not name or not team:
        return None
    details = entry.get("details") or {}
    player_id = None
    for link in athlete.get("links", []):
        href = link.get("href", "")
        if "/player/_/id/" in href:
            player_id = href.split("/id/")[1].split("/")[0]
            break
    return InjuredPlayer(
        team=from_espn(team),
        player=name,
        position=(athlete.get("position") or {}).get("abbreviation", ""),
        status=entry.get("status", ""),
        injury=details.get("type", "") or "",
        return_date=details.get("returnDate"),
        updated=entry.get("date"),
        comment=entry.get("shortComment", "") or "",
        espn_player_id=player_id,
    )


def fetch_injuries() -> transport.FetchResult:
    """data = list of InjuredPlayer for the whole league ([] if ESPN lists none).

    Fails when ESPN answers with anything other than status "success" and an
    `injuries` list, or when a team code isn't one of the 32 NHL teams (a new
    ESPN code would otherwise drop that team's players silently).

    meta: espn_timestamp (when ESPN built the feed), season, teams_listed."""
    result = transport.get_json(URL, service=SERVICE, label="espn/injuries", max_retries=4)
    if not result.ok:
        return result

    payload = result.data
    if payload.get("status") != "success" or not isinstance(payload.get("injuries"), list):
        return result.fail(f"unexpected ESPN payload (status={payload.get('status')!r})")

    players: list = []
    skipped = 0
    for team_block in payload["injuries"]:
        for entry in team_block.get("injuries", []):
            p = _parse_player(entry)
            if p is None:
                skipped += 1
            else:
                players.append(p)

    unknown = sorted({p.team for p in players} - set(TEAMS))
    if unknown:
        return result.fail(f"unknown team code(s) from ESPN: {', '.join(unknown)}")

    result.data = players
    result.meta.update({
        "espn_timestamp": payload.get("timestamp"),
        "season": (payload.get("season") or {}).get("displayName"),
        "teams_listed": sorted({p.team for p in players}),
        "skipped_entries": skipped,
    })
    print(f"  espn/injuries: {len(players)} player(s) across "
          f"{len(result.meta['teams_listed'])} team(s)"
          + (f", {skipped} entry(ies) without a name or team skipped" if skipped else ""))
    return result


def by_team(players: Iterable[InjuredPlayer]) -> dict:
    out: dict = {team: [] for team in TEAMS}
    for p in players:
        out.setdefault(p.team, []).append(p)
    return out


def scratched(players: Iterable[InjuredPlayer],
              statuses: Iterable[str] = OUT_STATUSES) -> list:
    wanted = {s.lower() for s in statuses}
    return [p for p in players if p.status.lower() in wanted]


def players_from_raw(rows: Iterable[dict]) -> list:
    """InjuredPlayer objects back from a saved raw file's data."""
    return [InjuredPlayer(**row) for row in rows]


def to_scratches_json(players: Iterable[InjuredPlayer], *, source_updated: Optional[str],
                      fetched_at: str, statuses: Iterable[str] = OUT_STATUSES) -> dict:
    """The scratches.json shape update_fantasy reads today. `details` keeps
    every listed player with its status; `scratched` holds only the names
    whose status is in `statuses`."""
    players = list(players)
    return {
        "scratched": [p.player for p in scratched(players, statuses)],
        "details": [asdict(p) for p in players],
        "source": "ESPN NHL injuries feed",
        "source_updated": source_updated,
        "fetched_at": fetched_at,
        "note": "Teams with no listed injuries do not appear in details.",
    }
