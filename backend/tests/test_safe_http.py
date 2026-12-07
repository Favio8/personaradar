import socket
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.services.safe_http import (
    UnsafeUrlError,
    assert_public_http_url,
    fetch_public_http,
    parse_ip_literal,
    safe_article_url,
)


def use_mock_http(
    monkeypatch: Any, handler: Callable[[httpx.Request], httpx.Response]
) -> None:
    monkeypatch.setattr(
        "app.services.safe_http._client",
        lambda timeout: httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout),
    )


def test_blocks_loopback_literals_without_dns() -> None:
    for url in (
        "http://127.0.0.1/rss",
        "http://localhost/rss",
        "http://[::1]/rss",
        "http://2130706433/rss",
        "http://169.254.169.254/latest",
        "http://10.0.0.8/internal",
        "http://198.18.0.42/rss",
    ):
        try:
            assert_public_http_url(url, resolve=False)
            raise AssertionError(f"expected block: {url}")
        except UnsafeUrlError:
            pass


def test_decimal_loopback_parses_as_ipv4() -> None:
    ip = parse_ip_literal("2130706433")
    assert ip is not None
    assert str(ip) == "127.0.0.1"


def test_safe_article_url_rejects_javascript() -> None:
    assert safe_article_url("javascript:alert(1)") is None
    assert safe_article_url("https://example.com/a") == "https://example.com/a"
    assert safe_article_url("https://example.com/a(1)") == "https://example.com/a%281%29"


def test_dns_to_loopback_is_blocked(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "app.services.safe_http.socket.getaddrinfo",
        lambda *_args, **_kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
        ],
    )
    try:
        assert_public_http_url("http://evil.example/rss", resolve=True)
        raise AssertionError("expected UnsafeUrlError")
    except UnsafeUrlError:
        pass


def test_fetch_does_not_follow_redirect_to_loopback(monkeypatch: Any) -> None:
    calls: list[str] = []

    def fake_get(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "example.com" in url:
            return httpx.Response(
                302,
                headers={"location": "http://127.0.0.1/rss"},
                request=request,
            )
        raise AssertionError(f"should not fetch {url}")

    def fake_assert(url: str, **_kwargs: object) -> str:
        if "127.0.0.1" in url:
            raise UnsafeUrlError("不允许订阅内网或本机地址")
        return url

    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", fake_assert)
    use_mock_http(monkeypatch, fake_get)
    try:
        fetch_public_http(
            "https://example.com/rss",
            headers={"User-Agent": "test"},
            timeout=5,
        )
        raise AssertionError("expected UnsafeUrlError")
    except UnsafeUrlError:
        pass
    assert calls == ["https://example.com/rss"]


def test_fake_ip_dns_still_rejected(monkeypatch: Any) -> None:
    import pytest

    monkeypatch.setattr(
        "app.services.safe_http.socket.getaddrinfo",
        lambda *_a, **_kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.42", 443)),
        ],
    )
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("https://news.example/rss")


def test_https_fetch_preserves_certificate_validation(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)

    from app.services import safe_http

    client = safe_http._client(5)
    assert client.follow_redirects is False
    client.close()
    use_mock_http(monkeypatch, lambda request: httpx.Response(200, content=b"<rss/>"))
    assert fetch_public_http("https://example.com/rss", headers={}, timeout=5).status_code == 200


def test_fetch_rejects_streamed_body_over_limit_without_content_length(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)

    def chunks() -> Any:
        for _ in range(64):
            yield b"x" * 1024

    use_mock_http(monkeypatch, lambda request: httpx.Response(200, content=chunks()))
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://example.com/big", headers={}, timeout=5, max_bytes=4096)


def test_fetch_rejects_declared_oversize_body(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(200, headers={"content-length": "999999"}, content=b"x"),
    )
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://example.com/big", headers={}, timeout=5, max_bytes=4096)


class _Peer:
    def __init__(self, address: str) -> None:
        self.address = address

    def get_extra_info(self, name: str) -> object:
        return (self.address, 443) if name == "server_addr" else None


def test_fetch_rejects_dns_rebinding_to_loopback_peer(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr("app.services.safe_http._proxy_ips", lambda: set())
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(
            200, content=b"secret", extensions={"network_stream": _Peer("127.0.0.1")}
        ),
    )
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://rebind.example/rss", headers={}, timeout=5)


def test_fetch_allows_local_proxy_peer(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr("app.services.safe_http._proxy_ips", lambda: {"127.0.0.1"})
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            headers={"content-type": "text/xml; charset=utf-8"},
            content="<rss>中文</rss>".encode(),
            extensions={"network_stream": _Peer("127.0.0.1")},
        ),
    )
    response = fetch_public_http("https://example.com/rss", headers={}, timeout=5)
    assert response.text == "<rss>中文</rss>"
    assert str(response.url) == "https://example.com/rss"


def test_fetch_returns_decoded_gzip_body(monkeypatch: Any) -> None:
    import gzip

    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(
            200, headers={"content-encoding": "gzip"}, content=gzip.compress(b"<rss/>")
        ),
    )
    response = fetch_public_http("https://example.com/rss", headers={}, timeout=5)
    assert response.content == b"<rss/>"