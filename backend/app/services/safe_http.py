"""Outbound URL checks so RSS fetch cannot reach lab-internal hosts."""

from __future__ import annotations

import ipaddress
import socket
import time
import urllib.request
from collections.abc import Callable
from urllib.parse import urljoin, urlparse

import httpx

MAX_REDIRECTS = 3
MAX_BODY_BYTES = 2 * 1024 * 1024
TOTAL_TIMEOUT_FACTOR = 4

_BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "metadata",
    "metadata.google.internal",
    "instance-data",
}
_BLOCKED_HOST_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".intranet",
    ".corp",
    ".lan",
)


class UnsafeUrlError(ValueError):
    """URL is not a public http(s) target."""


def _hostname(host: str) -> str:
    return host.strip().strip("[]").rstrip(".").casefold()


def parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = host.strip().strip("[]")
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        pass
    if cleaned.isdigit():
        try:
            value = int(cleaned)
            if 0 <= value <= 0xFFFFFFFF:
                return ipaddress.IPv4Address(value)
        except ValueError:
            return None
    lowered = cleaned.lower()
    if lowered.startswith("0x"):
        try:
            return ipaddress.IPv4Address(int(lowered, 16))
        except ValueError:
            return None
    return None


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return is_blocked_ip(mapped)
        sixtofour = ip.sixtofour
        if sixtofour is not None:
            return is_blocked_ip(sixtofour)
    return not ip.is_global


def _host_is_blocked_name(host: str) -> bool:
    name = _hostname(host)
    if not name or name in _BLOCKED_HOSTS:
        return True
    return any(name.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES)


def safe_article_url(url: str) -> str | None:
    """Accept http(s) article links without credentials. Does not resolve DNS."""
    raw = (url or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        return None
    if parsed.username or parsed.password:
        return None
    host = parsed.hostname
    if not host:
        return None
    if _host_is_blocked_name(host):
        return None
    literal = parse_ip_literal(host)
    if literal is not None and is_blocked_ip(literal):
        return None
    return raw.replace("\\", "").replace("(", "%28").replace(")", "%29")


def assert_public_http_shape(url: str) -> str:
    """Validate a public URL without local DNS resolution.

    Used before handing a URL to a self-hosted scraper running on its own
    network. The scraper must not receive localhost, private IP literals,
    internal names or single-label Docker service names.
    """
    raw = (url or "").strip()
    if not raw or len(raw) > 2048:
        raise UnsafeUrlError("地址为空或过长")
    if "\\" in raw or any(
        ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw
    ):
        raise UnsafeUrlError("地址包含非法字符")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeUrlError("只允许 http 或 https 地址")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("不允许带用户名或密码的地址")
    host = parsed.hostname
    if not host:
        raise UnsafeUrlError("地址缺少主机名")
    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsafeUrlError("端口不合法") from exc
    if port == 0:
        raise UnsafeUrlError("不允许访问该端口")
    if _host_is_blocked_name(host):
        raise UnsafeUrlError("不允许抓取内网或本机地址")
    literal = parse_ip_literal(host)
    if literal is not None:
        if is_blocked_ip(literal):
            raise UnsafeUrlError("不允许抓取内网或本机地址")
        return raw
    if "." not in _hostname(host):
        raise UnsafeUrlError("不允许抓取内网或单标签主机名")
    return raw


def assert_public_http_url(url: str, *, resolve: bool = True) -> str:
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeUrlError("只允许 http 或 https 地址")
    if parsed.username or parsed.password:
        raise UnsafeUrlError("不允许带用户名或密码的地址")
    host = parsed.hostname
    if not host:
        raise UnsafeUrlError("地址缺少主机名")
    if parsed.port == 0:
        raise UnsafeUrlError("不允许访问该端口")
    if _host_is_blocked_name(host):
        raise UnsafeUrlError("不允许订阅内网或本机地址")
    literal = parse_ip_literal(host)
    if literal is not None:
        if is_blocked_ip(literal):
            raise UnsafeUrlError("不允许订阅内网或本机地址")
        return raw
    if not resolve:
        return raw
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeUrlError("无法解析该主机名") from exc
    if not infos:
        raise UnsafeUrlError("无法解析该主机名")
    for info in infos:
        sockaddr = info[4]
        ip = ipaddress.ip_address(sockaddr[0])
        if is_blocked_ip(ip):
            raise UnsafeUrlError("不允许订阅内网或本机地址")
    return raw


def _client(timeout: float) -> httpx.Client:
    """Build the outbound client. Tests replace this with a MockTransport client."""
    return httpx.Client(timeout=timeout, follow_redirects=False)


def _proxy_ips() -> set[str]:
    """Addresses of configured proxies, which may legitimately be local."""
    ips: set[str] = set()
    for proxy in urllib.request.getproxies().values():
        host = urlparse(proxy if "://" in proxy else f"http://{proxy}").hostname
        if not host:
            continue
        try:
            ips.update(str(info[4][0]) for info in socket.getaddrinfo(host, None))
        except OSError:
            continue
    return ips


def _assert_public_peer(response: httpx.Response) -> None:
    """Reject a connection that DNS rebinding pointed at a private address.

    The URL check resolves the host once; the HTTP client resolves it again.
    Checking the connected peer closes that gap unless the peer is a proxy.
    """
    stream = response.extensions.get("network_stream")
    if stream is None:
        return
    server = stream.get_extra_info("server_addr")
    if not server:
        return
    try:
        peer = ipaddress.ip_address(str(server[0]).split("%", 1)[0])
    except ValueError:
        return
    if is_blocked_ip(peer) and str(peer) not in _proxy_ips():
        raise UnsafeUrlError("不允许访问内网或本机地址")


def _read_limited(response: httpx.Response, max_bytes: int, deadline: float) -> bytes:
    length = response.headers.get("content-length")
    if length and length.isdigit() and int(length) > max_bytes:
        raise UnsafeUrlError("响应内容过大")
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > max_bytes:
            raise UnsafeUrlError("响应内容过大")
        if time.monotonic() > deadline:
            raise httpx.ReadTimeout("响应读取超时", request=response.request)
        chunks.append(chunk)
    return b"".join(chunks)


def _detached(response: httpx.Response, body: bytes) -> httpx.Response:
    # The body is already decoded, so drop headers that describe the wire encoding.
    headers = [
        (key, value)
        for key, value in response.headers.multi_items()
        if key.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
    ]
    return httpx.Response(
        response.status_code,
        headers=headers,
        content=body,
        request=response.request,
        extensions={"http_version": response.extensions.get("http_version", b"HTTP/1.1")},
    )


def fetch_public_http(
    url: str,
    *,
    headers: dict[str, str],
    timeout: float,
    max_bytes: int = MAX_BODY_BYTES,
    allow_not_modified: bool = False,
    validate_url: Callable[[str], str] | None = None,
) -> httpx.Response:
    """GET a public URL with redirect, address, size and wall-clock limits.

    ``timeout`` bounds each network operation and, multiplied by
    ``TOTAL_TIMEOUT_FACTOR``, the whole request including redirects, so a
    server that trickles bytes cannot hold a worker indefinitely.
    """
    current = url.strip()
    deadline = time.monotonic() + timeout * TOTAL_TIMEOUT_FACTOR
    with _client(timeout) as client:
        for _ in range(MAX_REDIRECTS + 1):
            assert_public_http_url(current, resolve=True)
            if validate_url is not None:
                validate_url(current)
            with client.stream("GET", current, headers=headers) as response:
                _assert_public_peer(response)
                if allow_not_modified and response.status_code == 304:
                    return _detached(response, b"")
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise UnsafeUrlError("重定向缺少 Location")
                    current = urljoin(str(response.url), location)
                    continue
                if response.is_error:
                    response.read()
                    response.raise_for_status()
                body = _read_limited(response, max_bytes, deadline)
                return _detached(response, body)
    raise UnsafeUrlError("重定向次数过多")