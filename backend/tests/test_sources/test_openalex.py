from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from app.core.config import Settings
from app.services.paper_budgets import PaperWorkPaused
from app.services.sources import openalex
from app.services.sources.openalex import OpenAlexSource


def test_openalex_get_with_retry_retries_5xx_transport_and_transient_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(openalex.time, "sleep", sleeps.append)
    req = httpx.Request("GET", "https://api.openalex.org/works")
    responses: list[object] = [
        httpx.ConnectError("connection reset", request=req),
        httpx.Response(503, request=req),
        httpx.Response(200, json={"results": []}, request=req),
    ]
    calls = 0

    def fake_get(*_args, **_kwargs) -> httpx.Response:
        nonlocal calls
        item = responses[calls]
        calls += 1
        if isinstance(item, Exception):
            raise item
        assert isinstance(item, httpx.Response)
        return item

    monkeypatch.setattr(openalex.httpx, "get", fake_get)
    resp = OpenAlexSource._get_with_retry("https://api.openalex.org/works", params={}, headers={})
    assert resp.status_code == 200
    assert calls == 3
    assert len(sleeps) == 2

    # Transient 429 with short Retry-After retries inline.
    sleeps.clear()
    calls = 0
    responses = [
        httpx.Response(429, headers={"Retry-After": "2"}, text="slow down", request=req),
        httpx.Response(200, json={"results": []}, request=req),
    ]
    resp2 = OpenAlexSource._get_with_retry("https://api.openalex.org/works", params={}, headers={})
    assert resp2.status_code == 200
    assert calls == 2
    assert sleeps == [2.0]

    # Daily budget exhaustion 429 stops immediately without retrying inline.
    sleeps.clear()
    calls = 0
    responses = [
        httpx.Response(429, json={"error": "daily budget exhausted"}, request=req),
    ]
    resp3 = OpenAlexSource._get_with_retry("https://api.openalex.org/works", params={}, headers={})
    assert resp3.status_code == 429
    assert calls == 1
    assert sleeps == []


def test_openalex_pause_flushes_cooldown_without_committing_inside_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = MagicMock()
    session.get.return_value = None
    settings = Settings(_env_file=None)
    req = httpx.Request("GET", "https://api.openalex.org/works")

    monkeypatch.setattr(openalex, "reserve_request", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        openalex.httpx,
        "get",
        lambda *_a, **_kw: httpx.Response(
            429, headers={"Retry-After": "120"}, json={"error": "budget pace limit"}, request=req
        ),
    )

    def fake_cached_query(_session, _key_parts, fetch, *, hours=24):
        return fetch()

    monkeypatch.setattr(openalex, "cached_query", fake_cached_query)

    source = OpenAlexSource(session, settings)
    with pytest.raises(PaperWorkPaused):
        source.query("transformer")

    session.commit.assert_not_called()
    session.execute.assert_called_once()
    session.flush.assert_called_once()
