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


def test_safe_article_url_rejects_backslashes_controls_and_empty_credentials() -> None:
    for bad in (
        r"https://example.com\@127.0.0.1/secret",
        r"https://example.com\path",
        "https://example.com/a\x00b",
        "https://example.com/a\x1fb",
        "https://example.com/a\x7fb",
        "http://:@example.com/path",
        "https://user:@example.com/path",
        "https://:pass@example.com/path",
    ):
        assert safe_article_url(bad) is None, f"expected None for {bad!r}"

    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("http://:@example.com/path", resolve=False)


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

    monkeypatch.setattr("app.services.safe_http.urllib.request.getproxies", lambda: {})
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
    def __init__(self, address: str, port: int = 443) -> None:
        self.address = address
        self.port = port

    def get_extra_info(self, name: str) -> object:
        return (self.address, self.port) if name == "server_addr" else None


def test_blocks_shorthand_octal_and_hex_loopback_literals() -> None:
    for url in (
        "http://127.1/rss",
        "http://127.0.1/rss",
        "http://0177.0.0.1/rss",
        "http://0x7f.0.0.1/rss",
        "http://0x7f000001/rss",
        "http://[::ffff:127.0.0.1]/rss",
        "http://example.com:99999/rss",
    ):
        with pytest.raises(UnsafeUrlError):
            assert_public_http_url(url, resolve=False)


def test_fetch_rejects_dns_rebinding_to_loopback_peer(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr("app.services.safe_http.urllib.request.getproxies", lambda: {})
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(
            200, content=b"secret", extensions={"network_stream": _Peer("127.0.0.1", 11434)}
        ),
    )
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://rebind.example/rss", headers={}, timeout=5)


def test_fetch_allows_only_configured_local_proxy_port(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)
    monkeypatch.setattr(
        "app.services.safe_http.urllib.request.getproxies",
        lambda: {"https": "http://127.0.0.1:7890"},
    )
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            headers={"content-type": "text/xml; charset=utf-8"},
            content="<rss>中文</rss>".encode(),
            extensions={"network_stream": _Peer("127.0.0.1", 7890)},
        ),
    )
    response = fetch_public_http("https://example.com/rss", headers={}, timeout=5)
    assert response.text == "<rss>中文</rss>"
    assert str(response.url) == "https://example.com/rss"

    # Same loopback IP on a different port (e.g., Ollama 11434) MUST be blocked!
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=b'{"models": []}',
            extensions={"network_stream": _Peer("127.0.0.1", 11434)},
        ),
    )
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://rebind.example/api/tags", headers={}, timeout=5)

    # IPv4-mapped IPv6 on the wrong port is also blocked.
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=b"secret",
            extensions={"network_stream": _Peer("::ffff:127.0.0.1", 11434)},
        ),
    )
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://rebind.example/api/tags", headers={}, timeout=5)


def test_fetch_rejects_local_proxy_peer_when_scheme_or_no_proxy_disallows(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)
    # Only http proxy configured, not https
    monkeypatch.setattr(
        "app.services.safe_http.urllib.request.getproxies",
        lambda: {"http": "http://127.0.0.1:7890"},
    )
    use_mock_http(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=b"secret",
            extensions={"network_stream": _Peer("127.0.0.1", 7890)},
        ),
    )
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://rebind.example/rss", headers={}, timeout=5)

    # Host matches NO_PROXY -> loopback proxy port must not be allowed
    monkeypatch.setattr(
        "app.services.safe_http.urllib.request.getproxies",
        lambda: {"https": "http://127.0.0.1:7890", "no": "rebind.example"},
    )
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://rebind.example/rss", headers={}, timeout=5)


def test_fetch_bounds_error_response_body(monkeypatch: Any) -> None:
    monkeypatch.setattr("app.services.safe_http.assert_public_http_url", lambda url, **_kw: url)
    read_chunks = 0

    def huge_error_chunks() -> Any:
        nonlocal read_chunks
        for _ in range(1000):
            read_chunks += 1
            yield b"e" * 4096

    use_mock_http(monkeypatch, lambda request: httpx.Response(500, content=huge_error_chunks()))
    with pytest.raises(httpx.HTTPStatusError):
        fetch_public_http("https://example.com/err", headers={}, timeout=5, max_bytes=8192)
    assert read_chunks <= 4


def test_assert_public_peer_explicit_proxy_and_trust_env_false(monkeypatch: Any) -> None:
    from app.services.safe_http import assert_public_peer

    monkeypatch.setattr(
        "app.services.safe_http.urllib.request.getproxies",
        lambda: {"https": "http://127.0.0.1:7890"},
    )
    req = httpx.Request("GET", "https://example.com/paper.pdf")
    # With trust_env=False and no explicit proxy_url, system env proxy is ignored and blocked.
    resp_env = httpx.Response(
        200, request=req, extensions={"network_stream": _Peer("127.0.0.1", 7890)}
    )
    with pytest.raises(UnsafeUrlError):
        assert_public_peer(resp_env, proxy_url=None, trust_env=False)

    # With explicit proxy_url, only that exact (IP, port) is allowed.
    resp_explicit = httpx.Response(
        200, request=req, extensions={"network_stream": _Peer("127.0.0.1", 8080)}
    )
    assert_public_peer(resp_explicit, proxy_url="http://127.0.0.1:8080", trust_env=False)
    with pytest.raises(UnsafeUrlError):
        assert_public_peer(resp_env, proxy_url="http://127.0.0.1:8080", trust_env=False)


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


def test_proxy_allows_unresolvable_and_fake_ip_public_hosts_while_blocking_ssrf(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(
        "app.services.safe_http.urllib.request.getproxies",
        lambda: {"https": "http://127.0.0.1:7890", "http": "http://127.0.0.1:7890"},
    )
    # Local DNS cannot resolve host (only reachable via proxy).
    monkeypatch.setattr(
        "app.services.safe_http.socket.getaddrinfo",
        lambda *_a, **_kw: (_ for _ in ()).throw(socket.gaierror("No such host")),
    )
    assert (
        assert_public_http_url("https://ijarsct.co.in/Paper40915.pdf", resolve=True)
        == "https://ijarsct.co.in/Paper40915.pdf"
    )

    # Clash fake-IP DNS response (198.18.0.0/15) must not block proxied public hosts.
    monkeypatch.setattr(
        "app.services.safe_http.socket.getaddrinfo",
        lambda *_a, **_kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.42", 443)),
        ],
    )
    assert (
        assert_public_http_url("https://ijarsct.co.in/Paper40915.pdf", resolve=True)
        == "https://ijarsct.co.in/Paper40915.pdf"
    )

    # Literal private/loopback/fake-IP, localhost, internal suffixes, and single-label hosts
    # MUST still be blocked even when a proxy is active.
    for blocked in (
        "http://127.0.0.1/secret",
        "http://127.0.0.1./secret",
        "http://localhost:11434/api/tags",
        "http://10.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://198.18.0.42/secret",
        "http://redis:6379/",
        "http://postgres/",
        "http://metadata.google.internal/",
    ):
        with pytest.raises(UnsafeUrlError):
            assert_public_http_url(blocked, resolve=True)

    # When NO_PROXY bypasses the proxy for a host, local DNS resolution is still enforced.
    monkeypatch.setattr(
        "app.services.safe_http.urllib.request.getproxies",
        lambda: {
            "https": "http://127.0.0.1:7890",
            "no": "ijarsct.co.in",
        },
    )
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("https://ijarsct.co.in/Paper40915.pdf", resolve=True)


def test_proxy_redirect_chain_blocks_internal_hop(monkeypatch: Any) -> None:
    monkeypatch.setattr(
        "app.services.safe_http.urllib.request.getproxies",
        lambda: {"https": "http://127.0.0.1:7890", "http": "http://127.0.0.1:7890"},
    )
    monkeypatch.setattr(
        "app.services.safe_http.socket.getaddrinfo",
        lambda *_a, **_kw: (_ for _ in ()).throw(socket.gaierror("No such host")),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "doi.org":
            return httpx.Response(
                302,
                headers={"location": "http://redis:6379/secret"},
                request=request,
                extensions={"network_stream": _Peer("127.0.0.1", 7890)},
            )
        raise AssertionError(f"must not fetch {request.url}")

    use_mock_http(monkeypatch, handler)
    with pytest.raises(UnsafeUrlError):
        fetch_public_http("https://doi.org/10.48175/ijarsct-40915", headers={}, timeout=5)


def test_assert_public_peer_reports_closed_socket_clearly() -> None:
    from app.services.safe_http import ClosedConnectionPeerError, assert_public_peer

    class _ClosedStream:
        def get_extra_info(self, name: str) -> object:
            raise OSError(10038, "operation on a closed socket")

    req = httpx.Request("POST", "https://files.zotero.net/upload")
    resp = httpx.Response(201, request=req, extensions={"network_stream": _ClosedStream()})
    with pytest.raises(ClosedConnectionPeerError, match="closed"):
        assert_public_peer(resp, trust_env=True)


def test_blocks_ipv6_nat64_embedded_private_and_loopback_ips() -> None:
    import ipaddress

    from app.services.safe_http import is_blocked_ip

    for blocked_ip in (
        "64:ff9b::127.0.0.1",
        "64:ff9b::169.254.169.254",
        "64:ff9b::10.0.0.1",
        "64:ff9b::192.168.1.1",
    ):
        assert is_blocked_ip(ipaddress.ip_address(blocked_ip)) is True
        with pytest.raises(UnsafeUrlError):
            assert_public_http_url(f"http://[{blocked_ip}]/latest/meta-data/", resolve=False)

    assert is_blocked_ip(ipaddress.ip_address("64:ff9b::8.8.8.8")) is False
    assert (
        assert_public_http_url("https://[64:ff9b::8.8.8.8]/feed.xml", resolve=False)
        == "https://[64:ff9b::8.8.8.8]/feed.xml"
    )
