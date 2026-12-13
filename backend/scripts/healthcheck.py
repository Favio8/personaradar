"""Usage: python scripts/healthcheck.py [--no-redis] <process_pattern>

Reads /proc/<pid>/cmdline and checks if a process matches the pattern.
When CELERY_BROKER_URL or REDIS_URL is configured (and --no-redis is not set),
also performs a fast 2-second Redis PING to detect broker disconnects.

Designed as a zero-dependency healthcheck for Docker containers.
"""

import os
import re
import socket
import ssl
import sys
import urllib.parse


def _resp_command(*parts: str) -> bytes:
    chunks = [f"*{len(parts)}\r\n".encode()]
    for part in parts:
        encoded = part.encode()
        chunks.append(f"${len(encoded)}\r\n".encode() + encoded + b"\r\n")
    return b"".join(chunks)


def _read_line(sock: socket.socket) -> bytes:
    buf = bytearray()
    while not buf.endswith(b"\r\n"):
        chunk = sock.recv(256)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > 4096:
            break
    return bytes(buf)


def check_redis(url: str, timeout: float = 2.0) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"redis", "rediss"}:
        return True
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    username = urllib.parse.unquote(parsed.username) if parsed.username else ""
    password = urllib.parse.unquote(parsed.password) if parsed.password is not None else None
    try:
        raw_sock = socket.create_connection((host, port), timeout=timeout)
        raw_sock.settimeout(timeout)
        if parsed.scheme == "rediss":
            context = ssl.create_default_context()
            sock: socket.socket = context.wrap_socket(raw_sock, server_hostname=host)
        else:
            sock = raw_sock
        with sock:
            if password:
                auth_cmd = (
                    _resp_command("AUTH", username, password)
                    if username
                    else _resp_command("AUTH", password)
                )
                sock.sendall(auth_cmd)
                if not _read_line(sock).startswith(b"+OK"):
                    return False
            sock.sendall(_resp_command("PING"))
            return _read_line(sock).startswith(b"+PONG")
    except OSError:
        return False


def _matches_process(pattern: re.Pattern[str]) -> bool:
    own_pid = str(os.getpid())
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or entry == own_pid:
            continue
        try:
            with open(f"/proc/{entry}/cmdline", encoding="utf-8", errors="replace") as f:
                cmdline = f.read().replace("\0", " ")
        except OSError:
            continue
        if pattern.search(cmdline):
            return True
    return False


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    skip_redis = False
    while args and args[0] in {"--no-redis", "--skip-redis"}:
        skip_redis = True
        args.pop(0)
    if len(args) < 1:
        sys.exit(1)
    target = re.compile(args[0])
    if not _matches_process(target):
        sys.exit(1)

    if not skip_redis and os.environ.get("HEALTHCHECK_SKIP_REDIS", "").lower() not in {
        "1",
        "true",
        "yes",
    }:
        broker_url = (
            os.environ.get("CELERY_BROKER_URL") or os.environ.get("REDIS_URL") or ""
        ).strip()
        if broker_url and not check_redis(broker_url, timeout=2.0):
            sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
