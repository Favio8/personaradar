"""Unit tests for the direct/Firecrawl fetch provider (no real network)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.core.config import Settings
from app.services import web_fetch
from app.services.safe_http import UnsafeUrlError, assert_public_http_shape
from app.services.web_fetch import (
    FetchedPage,
    FetchError,
    fetch_page,
    reserve_firecrawl_budget,
)

_REAL_HTTPX_CLIENT = httpx.Client


class FakeRedis:
    def __init__(self, values: dict[str, int] | None = None) -> None:
        self.values = values or {}
        self.expires: dict[str, int] = {}

    def incr(self, key: str) -> int:
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    def expire(self, key: str, ttl: int) -> None:
        self.expires[key] = ttl

    def get(self, key: str) -> int | None:
        return self.values.get(key)


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "_env_file": None,
        "lab_url_fetch_mode": "auto",
        "lab_firecrawl_base_url": "http://firecrawl:3002",
        "lab_firecrawl_timeout_seconds": 10,
        "lab_firecrawl_daily_limit": 10,
        "lab_firecrawl_min_body_chars": 100,
    }
    values.update(overrides)
    return Settings(**values)


def _response(
    text: str = "",
    *,
    content: bytes | None = None,
    content_type: str = "text/html",
) -> httpx.Response:
    body = content if content is not None else text.encode("utf-8")
    return httpx.Response(
        200,
        content=body,
        headers={"content-type": content_type},
        request=httpx.Request("GET", "https://example.com"),
    )


def _firecrawl_client(handler: Any) -> Any:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    return factory


def _page(provider: str, *, body_chars: int = 500, fallback: str | None = None) -> FetchedPage:
    return FetchedPage(
        url="https://example.com",
        final_url="https://example.com",
        provider=provider,  # type: ignore[arg-type]
        kind="html" if provider == "direct" else "markdown",
        body=b"<html></html>" if provider == "direct" else None,
        text="body " * body_chars,
        title="Title",
        description="",
        author="",
        published="",
        metadata={},
        status_code=200,
        fallback_reason=fallback,
        body_chars=body_chars,
        duration_ms=1,
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost",
        "http://127.0.0.1",
        "http://127.0.0.1:8080/x",
        "http://10.0.0.1",
        "http://172.16.0.1",
        "http://192.168.1.1",
        "http://[::1]",
        "http://169.254.169.254",
        "http://2130706433",
        "http://0x7f000001",
        "http://firecrawl-api",
        "http://postgres:5432",
        "http://foo.local",
        "http://foo.internal",
        "ftp://example.com",
        "https://user:pass@example.com",
        "https://example.com:0",
        "https://example.com\\@evil.com",
        "https://exa mple.com",
    ],
)
def test_public_http_shape_blocks_non_public_targets(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        assert_public_http_shape(url)


def test_public_http_shape_allows_public_hosts() -> None:
    assert assert_public_http_shape("https://example.com/path") == "https://example.com/path"
    assert assert_public_http_shape("https://93.184.216.34/news") == "https://93.184.216.34/news"
    assert assert_public_http_shape("https://alice.github.io/post") == "https://alice.github.io/post"


def test_direct_html_extracts_body(monkeypatch: pytest.MonkeyPatch) -> None:
    html = (
        "<html><body><article><h1>Title</h1><p>"
        + ("word " * 300)
        + "</p></article></body></html>"
    )
    monkeypatch.setattr(web_fetch, "fetch_public_http", lambda *a, **k: _response(html))
    page = fetch_page(
        "https://example.com",
        settings=_settings(lab_url_fetch_mode="direct"),
        redis_client=FakeRedis(),
    )
    assert page.provider == "direct"
    assert page.kind == "html"
    assert "word" in page.text
    assert "word" in page.html
    assert page.body_chars > 100


def test_direct_html_respects_declared_charset(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = "<html><body><p>中文正文</p></body></html>"
    monkeypatch.setattr(
        web_fetch,
        "fetch_public_http",
        lambda *a, **k: _response(
            content=raw.encode("gbk"), content_type="text/html; charset=gbk"
        ),
    )
    page = fetch_page(
        "https://example.com",
        settings=_settings(lab_url_fetch_mode="direct"),
        redis_client=FakeRedis(),
    )
    assert "中文正文" in page.html


def test_direct_pdf_returns_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        web_fetch,
        "fetch_public_http",
        lambda *a, **k: _response(content=b"%PDF-1.4 test", content_type="application/pdf"),
    )
    page = fetch_page(
        "https://example.com/a.pdf",
        settings=_settings(lab_url_fetch_mode="direct"),
        redis_client=FakeRedis(),
    )
    assert page.provider == "direct"
    assert page.kind == "pdf"
    assert page.body == b"%PDF-1.4 test"


def test_firecrawl_success(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v2/scrape"
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "# Firecrawl Title\n\nBody text",
                    "metadata": {
                        "title": "Firecrawl Title",
                        "description": "Desc",
                        "author": "Alice",
                        "statusCode": 200,
                        "sourceURL": "https://example.com/final",
                    },
                },
            },
        )

    monkeypatch.setattr(web_fetch.httpx, "Client", _firecrawl_client(handler))
    page = fetch_page(
        "https://example.com",
        settings=_settings(lab_url_fetch_mode="firecrawl"),
        redis_client=FakeRedis(),
    )
    assert page.provider == "firecrawl"
    assert page.kind == "markdown"
    assert page.title == "Firecrawl Title"
    assert page.author == "Alice"
    assert page.final_url == "https://example.com/final"
    assert page.body_chars > 0


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "unauthorized"),
        (403, "challenge"),
        (429, "rate_limited"),
        (500, "provider_unavailable"),
    ],
)
def test_firecrawl_http_errors(
    monkeypatch: pytest.MonkeyPatch, status: int, reason: str
) -> None:
    monkeypatch.setattr(
        web_fetch.httpx,
        "Client",
        _firecrawl_client(lambda request: httpx.Response(status)),
    )
    with pytest.raises(FetchError) as exc:
        fetch_page(
            "https://example.com",
            settings=_settings(lab_url_fetch_mode="firecrawl"),
            redis_client=FakeRedis(),
        )
    assert exc.value.reason == reason


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        ({"success": False, "error": "boom"}, "provider_error"),
        ({"success": True, "data": {"markdown": ""}}, "empty_body"),
        (
            {"success": True, "data": {"markdown": "# T", "metadata": {"statusCode": 403}}},
            "challenge",
        ),
    ],
)
def test_firecrawl_business_errors(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any], reason: str
) -> None:
    monkeypatch.setattr(
        web_fetch.httpx,
        "Client",
        _firecrawl_client(lambda request: httpx.Response(200, json=payload)),
    )
    with pytest.raises(FetchError) as exc:
        fetch_page(
            "https://example.com",
            settings=_settings(lab_url_fetch_mode="firecrawl"),
            redis_client=FakeRedis(),
        )
    assert exc.value.reason == reason


def test_auto_falls_back_on_direct_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any, **kwargs: Any) -> FetchedPage:
        raise FetchError("http_error", "403")

    called: list[str] = []

    def firecrawl(*args: Any, **kwargs: Any) -> FetchedPage:
        called.append("firecrawl")
        return _page("firecrawl")

    monkeypatch.setattr(web_fetch, "_fetch_direct", fail)
    monkeypatch.setattr(web_fetch, "_fetch_firecrawl", firecrawl)
    page = fetch_page(
        "https://example.com", settings=_settings(), redis_client=FakeRedis()
    )
    assert page.provider == "firecrawl"
    assert page.fallback_reason == "direct_http_error"
    assert called == ["firecrawl"]


def test_auto_falls_back_on_short_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        web_fetch, "_fetch_direct", lambda *a, **k: _page("direct", body_chars=10)
    )
    monkeypatch.setattr(
        web_fetch, "_fetch_firecrawl", lambda *a, **k: _page("firecrawl", body_chars=500)
    )
    page = fetch_page(
        "https://example.com", settings=_settings(), redis_client=FakeRedis()
    )
    assert page.provider == "firecrawl"
    assert page.fallback_reason == "direct_short_body"


def test_auto_does_not_fall_back_on_private_resolution_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def private(*args: Any, **kwargs: Any) -> Any:
        raise UnsafeUrlError("不允许订阅内网或本机地址")

    called: list[str] = []
    monkeypatch.setattr(web_fetch, "fetch_public_http", private)
    monkeypatch.setattr(
        web_fetch,
        "_fetch_firecrawl",
        lambda *a, **k: called.append("firecrawl") or _page("firecrawl"),
    )
    with pytest.raises(FetchError) as exc:
        fetch_page(
            "https://example.com/article",
            settings=_settings(),
            redis_client=FakeRedis(),
        )
    assert exc.value.reason == "unsafe_url"
    assert called == []


def test_auto_allows_explicitly_allowlisted_split_horizon_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def private(*args: Any, **kwargs: Any) -> Any:
        raise UnsafeUrlError("不允许订阅内网或本机地址")

    monkeypatch.setattr(web_fetch, "fetch_public_http", private)
    monkeypatch.setattr(
        web_fetch, "_fetch_firecrawl", lambda *a, **k: _page("firecrawl")
    )
    page = fetch_page(
        "https://docs.example.com/article",
        settings=_settings(lab_firecrawl_split_horizon_hosts="example.com"),
        redis_client=FakeRedis(),
    )
    assert page.provider == "firecrawl"
    assert page.fallback_reason == "direct_private_resolution"


def test_unsafe_shape_never_calls_firecrawl(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[str] = []
    monkeypatch.setattr(
        web_fetch,
        "_fetch_firecrawl",
        lambda *a, **k: called.append("firecrawl") or _page("firecrawl"),
    )
    with pytest.raises(FetchError) as exc:
        fetch_page(
            "http://127.0.0.1:8000/admin",
            settings=_settings(),
            redis_client=FakeRedis(),
        )
    assert exc.value.reason == "unsafe_url"
    assert called == []


def test_unsafe_url_never_calls_firecrawl(monkeypatch: pytest.MonkeyPatch) -> None:
    def unsafe(*args: Any, **kwargs: Any) -> FetchedPage:
        raise FetchError("unsafe_url", "blocked")

    called: list[str] = []
    monkeypatch.setattr(web_fetch, "_fetch_direct", unsafe)
    monkeypatch.setattr(
        web_fetch,
        "_fetch_firecrawl",
        lambda *a, **k: called.append("firecrawl") or _page("firecrawl"),
    )
    with pytest.raises(FetchError) as exc:
        fetch_page("https://example.com", settings=_settings(), redis_client=FakeRedis())
    assert exc.value.reason == "unsafe_url"
    assert called == []


def test_budget_limit_and_date() -> None:
    fake = FakeRedis()
    settings = _settings(lab_firecrawl_daily_limit=2)
    moment = datetime(2026, 10, 20, 0, 0, tzinfo=UTC)
    assert reserve_firecrawl_budget(fake, settings, moment=moment) == 1
    assert "lab:firecrawl:calls:2026-10-20" in fake.values
    assert reserve_firecrawl_budget(fake, settings, moment=moment) == 2
    with pytest.raises(FetchError) as exc:
        reserve_firecrawl_budget(fake, settings, moment=moment)
    assert exc.value.reason == "budget_exhausted"


def test_zero_budget_blocks_firecrawl() -> None:
    with pytest.raises(FetchError) as exc:
        reserve_firecrawl_budget(
            FakeRedis(), _settings(lab_firecrawl_daily_limit=0)
        )
    assert exc.value.reason == "budget_exhausted"


def test_firecrawl_enforces_bounded_response_size(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Oversized Content-Length header rejected immediately.
    oversized_header = str(web_fetch._MAX_FIRECRAWL_RESPONSE_BYTES + 1)
    monkeypatch.setattr(
        web_fetch.httpx,
        "Client",
        _firecrawl_client(
            lambda _req: httpx.Response(
                200, headers={"content-length": oversized_header}, content=b"x"
            )
        ),
    )
    with pytest.raises(FetchError) as header_exc:
        fetch_page(
            "https://example.com",
            settings=_settings(lab_url_fetch_mode="firecrawl"),
            redis_client=FakeRedis(),
        )
    assert header_exc.value.reason == "invalid_response"

    # 2. Streaming response exceeding 5 MiB without Content-Length aborts early.
    chunks_read = 0

    class FakeStreamResponse:
        status_code = 200
        headers = httpx.Headers({})

        def __enter__(self) -> FakeStreamResponse:
            return self

        def __exit__(self, *_exc: Any) -> bool:
            return False

        def iter_bytes(self):
            nonlocal chunks_read
            for _ in range(10):
                chunks_read += 1
                yield b"z" * (2 * 1024 * 1024)

    class FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_exc: Any) -> bool:
            return False

        def stream(self, *_args: Any, **_kw: Any) -> FakeStreamResponse:
            return FakeStreamResponse()

    monkeypatch.setattr(web_fetch.httpx, "Client", FakeClient)
    with pytest.raises(FetchError) as stream_exc:
        fetch_page(
            "https://example.com",
            settings=_settings(lab_url_fetch_mode="firecrawl"),
            redis_client=FakeRedis(),
        )
    assert stream_exc.value.reason == "invalid_response"
    assert chunks_read == 3

