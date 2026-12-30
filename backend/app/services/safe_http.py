"""Outbound URL checks so RSS fetch cannot reach lab-internal hosts."""

from __future__ import annotations

import ipaddress
import socket
import time
import urllib.request
from collections.abc import Callable
from urllib.parse import ParseResult, urljoin, urlparse, urlunparse

import httpcore
import httpx
import idna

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


_PROXY_DEFAULT_PORTS = {
    "http": 80,
    "https": 443,
    "socks4": 1080,
    "socks4a": 1080,
    "socks5": 1080,
    "socks5h": 1080,
}
_MAX_ERROR_BODY_BYTES = 64 * 1024
# RFC 2544 benchmarking range, commonly used by Clash/Mihomo fake-ip DNS.
_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
# RFC 6052 Well-Known Prefix for IPv4-embedded IPv6 (NAT64).
_NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")
# Deprecated IPv4-compatible IPv6 (::/96) and RFC 2765 IPv4-translated IPv6 (::ffff:0:0/96).
_IPV4_COMPAT_NETWORK = ipaddress.ip_network("::/96")
_IPV4_TRANSLATED_NETWORK = ipaddress.ip_network("::ffff:0:0/96")
_SENSITIVE_REDIRECT_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization"})


class UnsafeUrlError(ValueError):
    """URL is not a public http(s) target."""


class UnsafeUrlShapeError(UnsafeUrlError):
    """URL syntax, scheme, credentials, port, or literal host is unsafe."""


class ResponseTooLargeError(UnsafeUrlError):
    """Response body exceeded the configured byte cap."""


class UnsafeRedirectError(UnsafeUrlError):
    """Redirect chain was invalid, exceeded max hops, or targeted a blocked host."""


class ClosedConnectionPeerError(RuntimeError):
    """Peer address inspection was attempted after the underlying socket closed."""


def _hostname(host: str) -> str:
    return host.strip().strip("[]").rstrip(".").casefold()


def _parse_ipv4_part(part: str) -> int | None:
    if not part:
        return None
    lowered = part.lower()
    if lowered.startswith("0x"):
        digits = lowered[2:]
        if not digits or not all(ch in "0123456789abcdef" for ch in digits):
            return None
        return int(digits, 16)
    if len(lowered) > 1 and lowered.startswith("0"):
        if not all(ch in "01234567" for ch in lowered):
            return None
        return int(lowered, 8)
    if not lowered.isascii() or not lowered.isdigit():
        return None
    return int(lowered, 10)


def parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = host.strip().strip("[]").rstrip(".")
    if not cleaned:
        return None
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        pass
    # Handle POSIX inet_aton forms: integer (2130706433), hex (0x7f000001),
    # shorthand dotted (127.1, 127.0.1), and octal/hex octets (0177.0.0.1, 0x7f.0.0.1).
    parts = cleaned.split(".")
    if 1 <= len(parts) <= 4:
        parsed_parts: list[int] = []
        for part in parts:
            value = _parse_ipv4_part(part)
            if value is None:
                return None
            parsed_parts.append(value)
        try:
            if len(parsed_parts) == 1:
                addr = parsed_parts[0]
                if 0 <= addr <= 0xFFFFFFFF:
                    return ipaddress.IPv4Address(addr)
            elif len(parsed_parts) == 2:
                a, b = parsed_parts
                if 0 <= a <= 0xFF and 0 <= b <= 0xFFFFFF:
                    return ipaddress.IPv4Address((a << 24) | b)
            elif len(parsed_parts) == 3:
                a, b, c = parsed_parts
                if 0 <= a <= 0xFF and 0 <= b <= 0xFF and 0 <= c <= 0xFFFF:
                    return ipaddress.IPv4Address((a << 24) | (b << 16) | c)
            else:
                a, b, c, d = parsed_parts
                if all(0 <= x <= 0xFF for x in (a, b, c, d)):
                    return ipaddress.IPv4Address((a << 24) | (b << 16) | (c << 8) | d)
        except ValueError:
            return None
    return None


def _canonical_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        mapped = ip.ipv4_mapped
        if mapped is not None:
            return is_blocked_ip(mapped)
        if ip in _NAT64_NETWORK or ip in _IPV4_TRANSLATED_NETWORK:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            return is_blocked_ip(embedded)
        if ip in _IPV4_COMPAT_NETWORK:
            return True
        sixtofour = ip.sixtofour
        if sixtofour is not None:
            return is_blocked_ip(sixtofour)
        teredo = ip.teredo
        if teredo is not None:
            server, client = teredo
            return is_blocked_ip(server) or is_blocked_ip(client)
    return (
        ip.is_multicast
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _host_is_blocked_name(host: str) -> bool:
    name = _hostname(host)
    if not name or name in _BLOCKED_HOSTS:
        return True
    return any(name.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES)


def _normalize_host_and_url(
    raw: str, parsed: ParseResult, *, blocked_message: str
) -> tuple[str, str, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    if "%" in (parsed.netloc or ""):
        raise UnsafeUrlShapeError("地址包含非法字符")
    host = parsed.hostname
    if not host:
        raise UnsafeUrlShapeError("地址缺少主机名")
    if ":" in host:
        literal = parse_ip_literal(host)
        if literal is None:
            raise UnsafeUrlShapeError("地址主机名不合法")
        if is_blocked_ip(literal):
            raise UnsafeUrlShapeError(blocked_message)
        return raw, str(literal), literal

    try:
        remapped = idna.uts46_remap(host, std3_rules=False, transitional=False)
    except idna.IDNAError as exc:
        raise UnsafeUrlShapeError("地址主机名不合法") from exc
    if not remapped or "%" in remapped or any(
        ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in remapped
    ):
        raise UnsafeUrlShapeError("地址主机名不合法")
    stripped = remapped.rstrip(".")
    if not stripped or stripped.startswith(".") or ".." in stripped:
        raise UnsafeUrlShapeError("地址主机名不合法")
    if not stripped.isascii():
        try:
            canonical = idna.encode(stripped, uts46=True).decode("ascii").casefold()
        except idna.IDNAError as exc:
            raise UnsafeUrlShapeError("地址主机名不合法") from exc
    else:
        canonical = stripped.casefold()
    if not canonical or _host_is_blocked_name(canonical):
        raise UnsafeUrlShapeError(blocked_message)
    literal = parse_ip_literal(canonical)
    if literal is not None and is_blocked_ip(literal):
        raise UnsafeUrlShapeError(blocked_message)
    if canonical != host.casefold() or remapped != host:
        port = parsed.port
        netloc = f"{canonical}:{port}" if port is not None else canonical
        raw = urlunparse(
            (
                parsed.scheme,
                netloc,
                parsed.path,
                parsed.params,
                parsed.query,
                parsed.fragment,
            )
        )
    return raw, canonical, literal


def safe_article_url(url: str) -> str | None:
    """Accept http(s) article links without credentials. Does not resolve DNS."""
    raw = (url or "").strip()
    if (
        not raw
        or "\\" in raw
        or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw)
    ):
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        _ = parsed.port
        canonical_url, _, _ = _normalize_host_and_url(
            raw, parsed, blocked_message="不允许内网或本机地址"
        )
    except (ValueError, UnsafeUrlError):
        return None
    return canonical_url.replace("(", "%28").replace(")", "%29")


def _validate_public_http_base(
    url: str, *, blocked_message: str
) -> tuple[str, str, str, int | None, ipaddress.IPv4Address | ipaddress.IPv6Address | None]:
    raw = (url or "").strip()
    if not raw or len(raw) > 2048:
        raise UnsafeUrlShapeError("地址为空或过长")
    if "\\" in raw or any(
        ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw
    ):
        raise UnsafeUrlShapeError("地址包含非法字符")
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeUrlShapeError("只允许 http 或 https 地址")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeUrlShapeError("不允许带用户名或密码的地址")
    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsafeUrlShapeError("端口不合法") from exc
    if port == 0:
        raise UnsafeUrlShapeError("不允许访问该端口")
    canonical_url, host, literal = _normalize_host_and_url(
        raw, parsed, blocked_message=blocked_message
    )
    return canonical_url, parsed.scheme, host, port, literal


def assert_public_http_shape(url: str) -> str:
    """Validate a public URL without local DNS resolution.

    Used before handing a URL to a self-hosted scraper running on its own
    network. The scraper must not receive localhost, private IP literals,
    internal names or single-label Docker service names.
    """
    raw, _, host, _, literal = _validate_public_http_base(
        url, blocked_message="不允许抓取内网或本机地址"
    )
    if literal is not None:
        return raw
    if "." not in _hostname(host):
        raise UnsafeUrlShapeError("不允许抓取内网或单标签主机名")
    return raw


def _is_fake_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    canonical = _canonical_ip(ip)
    return isinstance(canonical, ipaddress.IPv4Address) and canonical in _FAKE_IP_NETWORK


def assert_public_http_url(
    url: str,
    *,
    resolve: bool = True,
    proxy_url: str | None = None,
    trust_env: bool = True,
) -> str:
    raw, scheme, host, parsed_port, literal = _validate_public_http_base(
        url, blocked_message="不允许订阅内网或本机地址"
    )
    if literal is not None or not resolve:
        return raw
    using_proxy = bool(
        _active_proxy_urls(scheme, host, proxy_url=proxy_url, trust_env=trust_env)
    )
    if using_proxy and "." not in _hostname(host):
        raise UnsafeUrlError("不允许抓取内网或单标签主机名")
    port = parsed_port or (443 if scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        if using_proxy:
            return raw
        raise UnsafeUrlError("无法解析该主机名") from exc
    if not infos:
        if using_proxy:
            return raw
        raise UnsafeUrlError("无法解析该主机名")
    for info in infos:
        sockaddr = info[4]
        ip = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
        if using_proxy and _is_fake_ip(ip):
            continue
        if is_blocked_ip(ip):
            raise UnsafeUrlError("不允许订阅内网或本机地址")
    return raw


class _PinnedPublicNetworkBackend(httpcore.SyncBackend):
    """Resolve direct TCP targets once and connect to a validated public IP.

    Because httpcore invokes ``start_tls`` using the original hostname from the
    request origin, connecting to the validated IP eliminates DNS-rebinding
    TOCTOU without breaking TLS SNI or certificate hostname verification.
    """

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: object = None,
    ) -> httpcore.NetworkStream:
        cleaned = host.strip().strip("[]")
        literal = parse_ip_literal(cleaned)
        if literal is not None:
            if is_blocked_ip(literal):
                raise UnsafeUrlError("不允许访问内网或本机地址")
            target = str(literal)
        else:
            if _host_is_blocked_name(cleaned):
                raise UnsafeUrlError("不允许访问内网或本机地址")
            infos = socket.getaddrinfo(cleaned, port, type=socket.SOCK_STREAM)
            if not infos:
                raise UnsafeUrlError("无法解析该主机名")
            validated: list[str] = []
            for info in infos:
                ip_text = str(info[4][0]).split("%", 1)[0]
                ip = ipaddress.ip_address(ip_text)
                if is_blocked_ip(ip):
                    raise UnsafeUrlError("不允许访问内网或本机地址")
                validated.append(ip_text)
            target = validated[0]
        return super().connect_tcp(
            target,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,  # type: ignore[arg-type]
        )


def build_public_http_client(
    timeout: float,
    *,
    proxy_url: str | None = None,
    trust_env: bool = True,
) -> httpx.Client:
    """Create an httpx.Client whose direct transport pins validated public IPs."""
    client = httpx.Client(
        timeout=timeout,
        proxy=proxy_url,
        trust_env=trust_env,
        follow_redirects=False,
    )
    pool = getattr(getattr(client, "_transport", None), "_pool", None)
    if isinstance(pool, httpcore.ConnectionPool):
        pool._network_backend = _PinnedPublicNetworkBackend()
    return client


def _client(timeout: float) -> httpx.Client:
    """Build the outbound client. Tests replace this with a MockTransport client."""
    return build_public_http_client(timeout, trust_env=True)


def _host_bypasses_proxy(host: str, no_proxy: str) -> bool:
    if not no_proxy:
        return False
    target = _hostname(host)
    target_ip = parse_ip_literal(target)
    for raw_entry in no_proxy.split(","):
        entry = raw_entry.strip()
        if not entry:
            continue
        if entry == "*":
            return True
        if "://" in entry:
            parsed = urlparse(entry)
            entry = parsed.hostname or ""
        else:
            # Strip optional :port on non-IPv6 entries or [ipv6]:port.
            if entry.startswith("[") and "]" in entry:
                entry = entry[1 : entry.index("]")]
            elif entry.count(":") == 1 and "/" not in entry:
                entry = entry.split(":", 1)[0]
        if not entry:
            continue
        if "/" in entry and target_ip is not None:
            try:
                if _canonical_ip(target_ip) in ipaddress.ip_network(entry, strict=False):
                    return True
            except ValueError:
                continue
            continue
        normalized = _hostname(entry)
        if not normalized:
            continue
        if normalized.startswith("."):
            if target.endswith(normalized):
                return True
        elif target == normalized or target.endswith(f".{normalized}"):
            return True
    return False


def _active_proxy_urls(
    scheme: str = "",
    host: str = "",
    *,
    proxy_url: str | None = None,
    trust_env: bool = True,
) -> list[str]:
    if proxy_url:
        return [proxy_url]
    if not trust_env:
        return []
    proxies = urllib.request.getproxies()
    if host and _host_bypasses_proxy(host, proxies.get("no", "")):
        return []
    scheme_key = scheme.lower()
    if scheme_key in {"http", "https"}:
        active = proxies.get(scheme_key) or proxies.get("all")
        return [active] if active else []
    return [proxies[key] for key in ("http", "https", "all") if proxies.get(key)]


def _proxy_endpoints(
    scheme: str = "",
    host: str = "",
    *,
    proxy_url: str | None = None,
    trust_env: bool = True,
) -> set[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int]]:
    """Exact (IP, port) endpoints of the configured proxy that applies to this request.

    Matching both IP and port prevents a DNS-rebinding attack from riding a
    loopback proxy allowlist to hit unrelated local services such as Ollama,
    PostgreSQL or Redis on other localhost ports.
    """
    proxy_urls = _active_proxy_urls(scheme, host, proxy_url=proxy_url, trust_env=trust_env)
    if not proxy_urls:
        return set()

    endpoints: set[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, int]] = set()
    for raw_proxy in proxy_urls:
        parsed = urlparse(raw_proxy if "://" in raw_proxy else f"http://{raw_proxy}")
        proxy_host = parsed.hostname
        if not proxy_host:
            continue
        try:
            proxy_port = parsed.port
        except ValueError:
            continue
        if proxy_port is None:
            proxy_port = _PROXY_DEFAULT_PORTS.get((parsed.scheme or "http").lower())
        if proxy_port is None or proxy_port <= 0:
            continue
        literal = parse_ip_literal(proxy_host)
        if literal is not None:
            endpoints.add((_canonical_ip(literal), proxy_port))
            continue
        try:
            infos = socket.getaddrinfo(proxy_host, proxy_port, type=socket.SOCK_STREAM)
        except OSError:
            continue
        for info in infos:
            try:
                ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
            except ValueError:
                continue
            endpoints.add((_canonical_ip(ip), proxy_port))
    return endpoints


def assert_public_peer(
    response: httpx.Response,
    *,
    proxy_url: str | None = None,
    trust_env: bool = True,
) -> None:
    """Reject a connection that DNS rebinding pointed at a private address.

    The URL check resolves the host once; the HTTP client resolves it again.
    Checking the connected peer (IP and port) closes that gap unless the peer
    matches the exact configured proxy endpoint for this request.
    """
    stream = response.extensions.get("network_stream")
    if stream is None:
        return
    try:
        server = stream.get_extra_info("server_addr")
    except OSError as exc:
        raise ClosedConnectionPeerError(
            "Cannot verify peer address on a closed connection; "
            "call assert_public_peer while the response stream is still open"
        ) from exc
    if not server:
        return
    try:
        peer = _canonical_ip(ipaddress.ip_address(str(server[0]).split("%", 1)[0]))
    except (ValueError, IndexError) as exc:
        raise UnsafeUrlError("不允许访问内网或本机地址") from exc
    if not is_blocked_ip(peer):
        return
    if len(server) < 2 or not isinstance(server[1], int):
        raise UnsafeUrlError("不允许访问内网或本机地址")
    peer_port = server[1]
    req_scheme = response.request.url.scheme if response.request is not None else ""
    req_host = response.request.url.host if response.request is not None else ""
    if (peer, peer_port) not in _proxy_endpoints(
        req_scheme, req_host, proxy_url=proxy_url, trust_env=trust_env
    ):
        raise UnsafeUrlError("不允许访问内网或本机地址")


_assert_public_peer = assert_public_peer


def _read_limited(response: httpx.Response, max_bytes: int, deadline: float) -> bytes:
    length = response.headers.get("content-length")
    if length and length.isdigit() and int(length) > max_bytes:
        raise ResponseTooLargeError("响应内容过大")
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > max_bytes:
            raise ResponseTooLargeError("响应内容过大")
        if time.monotonic() > deadline:
            raise httpx.ReadTimeout("响应读取超时", request=response.request)
        chunks.append(chunk)
    return b"".join(chunks)


def _origin_tuple(url: str) -> tuple[str, str, int] | None:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").rstrip(".").casefold()
    if scheme not in {"http", "https"} or not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def _strip_sensitive_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        key: value
        for key, value in headers.items()
        if key.lower() not in _SENSITIVE_REDIRECT_HEADERS
    }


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
    max_redirects: int = MAX_REDIRECTS,
    max_total_seconds: float | None = None,
    allow_not_modified: bool = False,
    validate_url: Callable[[str], str] | None = None,
) -> httpx.Response:
    """GET a public URL with redirect, address, size and wall-clock limits.

    ``timeout`` bounds each network operation and, multiplied by
    ``TOTAL_TIMEOUT_FACTOR`` (or capped by ``max_total_seconds``), the whole
    request including redirects, so a server that trickles bytes cannot hold a
    worker indefinitely.
    """
    current = url.strip()
    total_budget = (
        max_total_seconds if max_total_seconds is not None else timeout * TOTAL_TIMEOUT_FACTOR
    )
    deadline = time.monotonic() + max(0.5, total_budget)
    initial_origin = _origin_tuple(current)
    req_headers = dict(headers)
    with _client(timeout) as client:
        for hop in range(max_redirects + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise httpx.ReadTimeout("请求总耗时超限")
            try:
                current = assert_public_http_url(current, resolve=True)
                if validate_url is not None:
                    current = validate_url(current)
            except UnsafeUrlError as exc:
                if hop > 0 and not isinstance(exc, UnsafeRedirectError):
                    raise UnsafeRedirectError(str(exc)) from exc
                raise
            if hop > 0 and _origin_tuple(current) != initial_origin:
                req_headers = _strip_sensitive_headers(req_headers)
            with client.stream(
                "GET",
                current,
                headers=req_headers,
                timeout=min(timeout, remaining),
            ) as response:
                _assert_public_peer(response)
                if allow_not_modified and response.status_code == 304:
                    return _detached(response, b"")
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise UnsafeRedirectError("重定向缺少 Location")
                    current = urljoin(str(response.url), location)
                    continue
                if response.is_error:
                    try:
                        error_body = _read_limited(
                            response, min(max_bytes, _MAX_ERROR_BODY_BYTES), deadline
                        )
                    except UnsafeUrlError:
                        error_body = b""
                    _detached(response, error_body).raise_for_status()
                body = _read_limited(response, max_bytes, deadline)
                return _detached(response, body)
    raise UnsafeRedirectError("重定向次数过多")