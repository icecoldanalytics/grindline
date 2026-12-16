"""Tests for raw_store.load_or_abort — the shared loader the prod readers use.

load_or_abort replaced ~8 near-identical per-script load_raw/load_games
wrappers. These pin its contract: return data (or the whole envelope), log the
fetch line, and abort with a SystemExit carrying "ABORTING: <why>. <keeping>"
on a RawDataError. A regression here could silently drop the envelope's
fetched_at that the signal capture + ticker timestamps (#60/#61) rely on.
"""
import pytest

import raw_store


ENV = {
    "name": "games",
    "for_date": "2026-12-10",
    "fetched_at": "2026-12-10T12:00:00+00:00",
    "data": {"g1": 1},
}


@pytest.fixture
def ok_load(monkeypatch):
    monkeypatch.setattr(raw_store, "load",
                        lambda name, *, max_age_hours=None, for_date=None: ENV)


@pytest.fixture
def failing_load(monkeypatch):
    def boom(name, *, max_age_hours=None, for_date=None):
        raise raw_store.RawDataError("games.json not found - did fetch_data.py run?")
    monkeypatch.setattr(raw_store, "load", boom)


def test_returns_data_by_default(ok_load):
    assert raw_store.load_or_abort("games", "2026-12-10") == {"g1": 1}


def test_returns_whole_envelope_when_asked(ok_load):
    env = raw_store.load_or_abort("games", "2026-12-10", return_envelope=True)
    # The envelope must carry fetched_at — the signal log + ticker read it.
    assert env["fetched_at"] == "2026-12-10T12:00:00+00:00"
    assert env["data"] == {"g1": 1}


def test_abort_raises_systemexit_with_reason_and_keeping(failing_load):
    with pytest.raises(SystemExit) as exc:
        raw_store.load_or_abort("games", "2026-12-10",
                                keeping="Keeping the previous dashboard.json.")
    msg = str(exc.value)
    assert msg.startswith("ABORTING:")
    assert "games.json not found" in msg
    assert "Keeping the previous dashboard.json." in msg


def test_abort_without_keeping_still_clean(failing_load):
    with pytest.raises(SystemExit) as exc:
        raw_store.load_or_abort("games", "2026-12-10")
    assert str(exc.value).startswith("ABORTING: games.json not found")


def test_site_now_is_site_tz_aware():
    import settings
    import datetime as _dt
    now = raw_store.site_now()
    assert now.tzinfo is not None
    # MT is a fixed offset (Alberta permanent UTC-6); site_now must carry it.
    assert now.utcoffset() == settings.SITE_TZ.utcoffset(_dt.datetime.now())


def test_site_today_matches_site_now_date():
    # site_today() is just site_now() formatted — they must never disagree.
    assert raw_store.site_today() == raw_store.site_now().strftime("%Y-%m-%d")
