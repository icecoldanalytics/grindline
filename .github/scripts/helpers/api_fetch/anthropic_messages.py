"""
Anthropic Messages API, through the official `anthropic` SDK.

Replaces: update_fantasy:223 (a hand-written requests.post with its own
retry loop). The SDK retries connection errors, 408, 409, 429 and 5xx itself,
honouring retry-after, so this module only maps the outcome onto FetchResult.

Named anthropic_messages, not anthropic, so it can't shadow the SDK package.
"""
from __future__ import annotations

from typing import Optional

import anthropic

from . import transport
import settings

SERVICE = "anthropic"
ENDPOINT = "https://api.anthropic.com/v1/messages"

# Model and limits match update_fantasy.py today, so switching to this
# module changes nothing about the picks. Pass `model` to change it.
DEFAULT_MODEL = settings.FANTASY_MODEL
DEFAULT_MAX_TOKENS = settings.FANTASY_MAX_TOKENS
DEFAULT_TIMEOUT = settings.FANTASY_TIMEOUT_SECONDS  # long generations needed more than 60s
DEFAULT_MAX_RETRIES = 2     # SDK retries on top of the first attempt (3 attempts, as today)


def _client(api_key: str, timeout: float, max_retries: int) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key, timeout=timeout, max_retries=max_retries)


def create_message(
    api_key: str,
    prompt: str,
    *,
    model: str = DEFAULT_MODEL,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    system: Optional[str] = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> transport.FetchResult:
    """One user prompt -> data = the reply text.

    Fails (ok=False) when the reply was cut off at max_tokens, refused, or
    has no text block, so a partial answer is never used as a full one.
    A thinking block can come before the text block; the text block is
    found by type, never by position."""
    if not api_key:
        return transport.FetchResult(False, SERVICE, ENDPOINT, error="no API key")

    kwargs = {"model": model, "max_tokens": max_tokens,
              "messages": [{"role": "user", "content": prompt}]}
    if system:
        kwargs["system"] = system

    client = _client(api_key, timeout, max_retries)
    try:
        message = client.messages.create(**kwargs)
    except anthropic.APIStatusError as e:
        # Covers 400, 401, 403, 404, 429 and 5xx once the SDK's retries are spent.
        # The body is where Anthropic says what it rejected; keep it.
        print(f"  anthropic: HTTP {e.status_code} - giving up")
        return transport.FetchResult(
            False, SERVICE, ENDPOINT, status_code=e.status_code,
            attempts=max_retries + 1, error=f"HTTP {e.status_code}",
            error_body=(e.response.text[:transport.MAX_BODY_CHARS]
                        if e.response is not None else None),
        )
    except anthropic.APITimeoutError:
        print("  anthropic: timeout - giving up")
        return transport.FetchResult(False, SERVICE, ENDPOINT, attempts=max_retries + 1,
                                     error="timeout")
    except anthropic.APIConnectionError as e:
        print(f"  anthropic: connection error {type(e).__name__} - giving up")
        return transport.FetchResult(False, SERVICE, ENDPOINT, attempts=max_retries + 1,
                                     error=f"connection error: {type(e).__name__}")

    result = transport.FetchResult(True, SERVICE, ENDPOINT, status_code=200)
    result.meta["request_id"] = getattr(message, "_request_id", None)
    result.meta["stop_reason"] = message.stop_reason
    result.meta["usage"] = {
        "input_tokens": message.usage.input_tokens,
        "output_tokens": message.usage.output_tokens,
    }

    if message.stop_reason == "refusal":
        return result.fail("model refused the request")
    if message.stop_reason == "max_tokens":
        return result.fail(f"reply cut off at max_tokens={max_tokens}")

    text = next((b.text for b in message.content if b.type == "text"), None)
    if text is None:
        return result.fail("reply has no text block")
    result.data = text
    return result


def strip_code_fence(text: str) -> str:
    """Remove a ```json ... ``` wrapper if the model added one."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()
