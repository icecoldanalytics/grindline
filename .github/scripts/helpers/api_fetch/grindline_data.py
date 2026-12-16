"""
Grindline's own published JSON (https://grindline.ca/data/*.json), read
over the web by the emailer repository.

Replaces: emailer daily_email:385 (fantasy.json), 457
(goalie_overlay_broad_backtest.json); gm_report:157 (player_hub.json),
174 (schedule_analysis.json).

Temporary: once the database exists, the emails read the tables directly.
"""
from __future__ import annotations

from typing import Optional

from . import transport
import settings

SERVICE = "grindline_site"
BASE = settings.SITE_DATA_URL


def fetch_site_json(name: str, expect_date: Optional[str] = None,
                    date_field: str = "date") -> transport.FetchResult:
    """data = the parsed file.

    With expect_date (YYYY-MM-DD), the file's `date_field` must match it,
    otherwise the result fails as stale, so an email never goes out with an
    old file. player_hub.json and schedule_analysis.json have no `date`;
    use check_generated() for those."""
    result = transport.get_json(f"{BASE}/{name}", service=SERVICE, label=f"site/{name}",
                                max_retries=3)
    if not result.ok or expect_date is None:
        return result
    found = result.data.get(date_field) if isinstance(result.data, dict) else None
    if found != expect_date:
        result.meta["stale_data"] = result.data
        result.fail(f"stale: {name} {date_field}={found!r}, expected {expect_date}")
    return result


def check_generated(result: transport.FetchResult, not_before: str,
                    field: str = "generated") -> transport.FetchResult:
    """Fail a fetched file whose `generated` timestamp is older than
    `not_before` (ISO date or datetime; compared as text, so use the same format)."""
    if not result.ok:
        return result
    generated = result.data.get(field) if isinstance(result.data, dict) else None
    if not generated or str(generated) < not_before:
        result.meta["stale_data"] = result.data
        result.fail(f"stale: {field}={generated!r}, expected on or after {not_before}")
    return result


def fetch_fantasy(today: str) -> transport.FetchResult:
    return fetch_site_json("fantasy.json", expect_date=today)


def fetch_emerging_edge_backtest() -> transport.FetchResult:
    return fetch_site_json("goalie_overlay_broad_backtest.json")


def fetch_player_hub() -> transport.FetchResult:
    return fetch_site_json("player_hub.json")


def fetch_schedule_analysis() -> transport.FetchResult:
    return fetch_site_json("schedule_analysis.json")
