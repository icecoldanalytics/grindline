"""
Supabase (service role):
  GET /rest/v1/roster_players
  GET /rest/v1/profiles
  GET /auth/v1/admin/users

Replaces: emailer gm_report:90, 112, 132.

Privacy: user email addresses are returned to the caller but never printed.
"""
from __future__ import annotations

from . import transport

SERVICE = "supabase"
USERS_PAGE_SIZE = 200


def _headers(service_key: str) -> dict:
    return {"apikey": service_key, "Authorization": f"Bearer {service_key}"}


def select(base_url: str, service_key: str, table: str, params: dict) -> transport.FetchResult:
    """data = rows from a PostgREST select, e.g. params={"select": "id", "email_opt_in": "eq.true"}."""
    url = f"{base_url.rstrip('/')}/rest/v1/{table}"
    if not base_url or not service_key:
        return transport.FetchResult(False, SERVICE, url, error="no Supabase URL or key")
    result = transport.get_json(url, headers=_headers(service_key), params=params,
                                service=SERVICE, label=f"supabase/{table}", max_retries=3)
    if result.ok and not isinstance(result.data, list):
        result.fail(f"{table} payload is not a list of rows")
    return result


def fetch_roster_rows(base_url: str, service_key: str) -> transport.FetchResult:
    return select(base_url, service_key, "roster_players",
                  {"select": "user_id,nhl_player_id,player_type"})


def fetch_opted_in_user_ids(base_url: str, service_key: str) -> transport.FetchResult:
    """data = set of user ids with email_opt_in = true."""
    result = select(base_url, service_key, "profiles",
                    {"select": "id", "email_opt_in": "eq.true"})
    if result.ok:
        result.data = {row["id"] for row in result.data}
    return result


def fetch_user_emails(base_url: str, service_key: str) -> transport.FetchResult:
    """data = {user_id: email} for every account, across all pages.
    gm_report today stops at a failed page and sends to the users it has;
    here a failed page fails the whole result."""
    url = f"{base_url.rstrip('/')}/auth/v1/admin/users"
    if not base_url or not service_key:
        return transport.FetchResult(False, SERVICE, url, error="no Supabase URL or key")
    out: dict = {}
    page = 1
    while True:
        result = transport.get_json(url, headers=_headers(service_key),
                                    params={"page": page, "per_page": USERS_PAGE_SIZE},
                                    service=SERVICE, label=f"supabase/users/{page}",
                                    max_retries=3)
        if not result.ok:
            return result
        users = result.data.get("users")
        if not isinstance(users, list):
            return result.fail("admin users payload has no users list")
        for u in users:
            if u.get("email"):
                out[u["id"]] = u["email"]
        if len(users) < USERS_PAGE_SIZE:
            break
        page += 1
    result.data = out
    print(f"  supabase/users: {len(out)} account(s)")
    return result
