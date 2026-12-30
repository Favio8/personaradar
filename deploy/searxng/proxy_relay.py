"""Restricted CONNECT relay to the existing host proxy; no public listener."""

import contextlib
import ipaddress
import os
import select
import socket
import socketserver

ALLOWED = set(filter(None, os.environ.get("RELAY_ALLOWED_IPS", "").split(",")))
BIND = os.environ.get("RELAY_BIND", "127.0.0.1")
_NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPAT_NETWORK = ipaddress.ip_network("::/96")
_IPV4_TRANSLATED_NETWORK = ipaddress.ip_network("::ffff:0:0/96")
_MAX_HEADER_BYTES = 16384


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_blocked_ip(ip.ipv4_mapped)
        if ip in _NAT64_NETWORK or ip in _IPV4_TRANSLATED_NETWORK:
            return _is_blocked_ip(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip in _IPV4_COMPAT_NETWORK:
            return True
        if ip.sixtofour is not None:
            return _is_blocked_ip(ip.sixtofour)
        if ip.teredo is not None:
            server, client = ip.teredo
            return _is_blocked_ip(server) or _is_blocked_ip(client)
    return (
        ip.is_multicast
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(20)
        if self.client_address[0] not in ALLOWED:
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            return
        data = bytearray()
        try:
            while b"\r\n\r\n" not in data and len(data) < _MAX_HEADER_BYTES:
                block = self.request.recv(4096)
                if not block:
                    return
                data.extend(block)
            if b"\r\n\r\n" not in data:
                self.request.sendall(b"HTTP/1.1 431 Request Header Fields Too Large\r\n\r\n")
                return
            method, target, _ = bytes(data).split(b"\r\n", 1)[0].decode("ascii").split()
            host, port = target.rsplit(":", 1)
            host = host.strip("[]")
            if method != "CONNECT" or port != "443" or not host or "%" in host:
                raise ValueError("Only public TLS destinations")
            addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            if not addresses:
                raise ValueError("Private destination")
            resolved_ips: list[str] = []
            for entry in addresses:
                ip_text = str(entry[4][0]).split("%", 1)[0]
                ip = ipaddress.ip_address(ip_text)
                if _is_blocked_ip(ip):
                    raise ValueError("Private destination")
                resolved_ips.append(ip_text)
            pinned_target = f"[{resolved_ips[0]}]" if ":" in resolved_ips[0] else resolved_ips[0]
            with socket.create_connection(("127.0.0.1", 7897), timeout=10) as upstream:
                # Never forward client-supplied proxy auth or extra headers.
                # Connect to the validated IP literal to prevent upstream DNS rebinding.
                connect_req = (
                    f"CONNECT {pinned_target}:443 HTTP/1.1\r\n"
                    f"Host: {pinned_target}:443\r\n\r\n"
                ).encode()
                upstream.sendall(connect_req)
                while True:
                    readable, _, _ = select.select([self.request, upstream], [], [], 40)
                    if not readable:
                        break
                    for source in readable:
                        chunk = source.recv(65536)
                        if not chunk:
                            return
                        (upstream if source is self.request else self.request).sendall(chunk)
        except (OSError, ValueError):
            with contextlib.suppress(OSError):
                self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    ALLOWED = set(os.environ["RELAY_ALLOWED_IPS"].split(","))
    BIND = os.environ["RELAY_BIND"]
    with Server((BIND, 17897), Handler) as server:
        server.serve_forever()
