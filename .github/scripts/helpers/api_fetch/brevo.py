"""
Brevo:
  GET  /v3/contacts/lists/{list_id}/contacts   (subscribers on a list)
  POST /v3/smtp/email                          (send one email)

Replaces: emailer daily_email:939 (list contacts), daily_email:955 and
gm_report:648 (send).

Privacy: nothing here prints or returns email addresses in log lines.
Callers should log counts only (today's scripts print every address).
"""
from __future__ import annotations

from typing import Optional, Sequence

from . import transport

SERVICE = "brevo"
BASE = "https://api.brevo.com/v3"
PAGE_SIZE = 100


def _headers(api_key: str) -> dict:
    return {"api-key": api_key, "Content-Type": "application/json"}


def list_contacts(api_key: str, list_id: str) -> transport.FetchResult:
    """data = every email address on the list, across all pages.
    If any page fails the whole result fails, so a send never goes to a
    partial list without the caller knowing."""
    url = f"{BASE}/contacts/lists/{list_id}/contacts"
    if not api_key or not list_id:
        return transport.FetchResult(False, SERVICE, url, error="no API key or list id")
    emails: list = []
    offset = 0
    while True:
        result = transport.get_json(url, headers=_headers(api_key),
                                    params={"limit": PAGE_SIZE, "offset": offset},
                                    service=SERVICE, label=f"brevo/list/{list_id}",
                                    max_retries=3)
        if not result.ok:
            return result
        contacts = result.data.get("contacts")
        if not isinstance(contacts, list):
            return result.fail("contacts payload has no contacts list")
        emails.extend(c["email"] for c in contacts if c.get("email"))
        if len(contacts) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
    result.data = emails
    print(f"  brevo/list/{list_id}: {len(emails)} contact(s)")
    return result


def send_email(
    api_key: str,
    *,
    sender_name: str,
    sender_email: str,
    subject: str,
    html: str,
    text: str,
    to: Sequence[str],
    bcc: Optional[Sequence[str]] = None,
) -> transport.FetchResult:
    """data = Brevo's messageId.

    Never retried: a timeout or 5xx can come back after Brevo has already
    sent the email, and a retry would send it twice."""
    url = f"{BASE}/smtp/email"
    if not api_key:
        return transport.FetchResult(False, SERVICE, url, error="no API key")
    payload = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [{"email": e} for e in to],
        "subject": subject,
        "htmlContent": html,
        "textContent": text,
    }
    if bcc:
        payload["bcc"] = [{"email": e} for e in bcc]
    result = transport.post(url, headers=_headers(api_key), json_body=payload,
                            service=SERVICE, label="brevo/send", max_retries=1)
    if result.ok:
        try:
            result.data = result.json().get("messageId")
        except ValueError:
            result.data = None
    return result
