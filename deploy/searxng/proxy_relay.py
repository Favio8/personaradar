"""Restricted CONNECT relay to the existing host proxy; no public listener."""

import ipaddress
import os
import select
import socket
import socketserver

ALLOWED = set(os.environ["RELAY_ALLOWED_IPS"].split(","))
BIND = os.environ["RELAY_BIND"]


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(20)
        if self.client_address[0] not in ALLOWED:
            self.request.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            return
        data = bytearray()
        try:
            while b"\r\n\r\n" not in data and len(data) < 16384:
                block = self.request.recv(4096)
                if not block:
                    return
                data.extend(block)
            method, target, _ = bytes(data).split(b"\r\n", 1)[0].decode("ascii").split()
            host, port = target.rsplit(":", 1)
            if method != "CONNECT" or port != "443":
                raise ValueError("Only public TLS destinations")
            addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
                raise ValueError("Private destination")
            with socket.create_connection(("127.0.0.1", 7897), timeout=10) as upstream:
                # Never forward client-supplied proxy authentication or extra request headers.
                upstream.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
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
            try:
                self.request.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except OSError:
                pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


with Server((BIND, 17897), Handler) as server:
    server.serve_forever()
