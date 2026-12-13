"""Read-only local Zotero desktop & attachment-sync environment diagnostics."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings

_CACHE_TTL_SECONDS = 30.0
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_PREF_BOOL_RE = re.compile(r'user_pref\(\s*"([^"]+)"\s*,\s*(true|false)\s*\)\s*;')
_PREF_STR_RE = re.compile(r'user_pref\(\s*"([^"]+)"\s*,\s*"((?:\\.|[^"\\])*)"\s*\)\s*;')
_SAFE_PREF_KEYS = frozenset(
    {
        "extensions.zotero.sync.storage.protocol",
        "extensions.zotero.sync.storage.enabled",
        "extensions.zotero.sync.storage.url",
        "extensions.zotero.httpServer.localAPI.enabled",
    }
)


def clear_diagnostics_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def _candidate_profile_dirs() -> list[Path]:
    dirs: list[Path] = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            dirs.append(Path(appdata) / "Zotero" / "Zotero" / "Profiles")
    elif sys.platform == "darwin":
        dirs.append(Path.home() / "Library" / "Application Support" / "Zotero" / "Profiles")
    else:
        dirs.append(Path.home() / ".zotero" / "zotero")
    return [d for d in dirs if d.is_dir()]


def _sanitize_webdav_host(raw: str) -> str | None:
    text = raw.strip()
    if not text:
        return None
    candidate = text if "://" in text else f"https://{text}"
    try:
        parsed = urlsplit(candidate)
        parsed_port = parsed.port
    except ValueError:
        return None
    host = (parsed.hostname or "").strip()
    if not host:
        return None
    port = f":{parsed_port}" if parsed_port and parsed_port not in {80, 443} else ""
    path = (parsed.path or "").rstrip("/")
    return f"{host}{port}{path}"


def read_local_zotero_sync_prefs(profile_dirs: list[Path] | None = None) -> dict[str, Any]:
    """Read ONLY non-secret sync storage preferences from local Zotero prefs.js."""
    roots = _candidate_profile_dirs() if profile_dirs is None else profile_dirs
    pref_files: list[Path] = []
    for root in roots:
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            prefs = child / "prefs.js"
            try:
                if prefs.is_file():
                    pref_files.append(prefs)
            except OSError:
                continue
    if not pref_files:
        return {
            "desktop_sync_protocol": "unknown",
            "desktop_webdav_host": None,
            "local_api_pref_enabled": None,
        }
    def _safe_mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return -1.0

    # Prefer the most recently modified Zotero profile prefs.js.
    pref_files.sort(key=_safe_mtime, reverse=True)
    values: dict[str, str | bool] = {}
    content: str | None = None
    for pref_file in pref_files:
        try:
            content = pref_file.read_text(encoding="utf-8", errors="ignore")[:512_000]
            break
        except OSError:
            continue
    if content is None:
        return {
            "desktop_sync_protocol": "unknown",
            "desktop_webdav_host": None,
            "local_api_pref_enabled": None,
        }
    for line in content.splitlines():
        if "extensions.zotero." not in line:
            continue
        m_str = _PREF_STR_RE.search(line)
        if m_str and m_str.group(1) in _SAFE_PREF_KEYS:
            values[m_str.group(1)] = m_str.group(2).replace('\\"', '"').replace("\\\\", "\\")
            continue
        m_bool = _PREF_BOOL_RE.search(line)
        if m_bool and m_bool.group(1) in _SAFE_PREF_KEYS:
            values[m_bool.group(1)] = m_bool.group(2) == "true"

    enabled = values.get("extensions.zotero.sync.storage.enabled", True)
    raw_protocol = str(values.get("extensions.zotero.sync.storage.protocol") or "").strip().lower()
    raw_url = str(values.get("extensions.zotero.sync.storage.url") or "")
    webdav_host = _sanitize_webdav_host(raw_url)
    if enabled is False:
        protocol = "disabled"
    elif raw_protocol == "webdav":
        protocol = "webdav"
    elif raw_protocol == "zotero":
        protocol = "zotero"
    elif webdav_host:
        protocol = "webdav"
    else:
        protocol = "zotero"
    local_api_enabled = values.get("extensions.zotero.httpServer.localAPI.enabled")
    return {
        "desktop_sync_protocol": protocol,
        "desktop_webdav_host": webdav_host if protocol == "webdav" else None,
        "local_api_pref_enabled": (
            local_api_enabled if isinstance(local_api_enabled, bool) else None
        ),
    }


def _probe_local_http(local_base_url: str) -> dict[str, Any]:
    url = local_base_url.rstrip("/") + "/api/"
    try:
        with httpx.Client(timeout=1.5, trust_env=False, follow_redirects=False) as client:
            resp = client.get(url, headers={"Zotero-API-Version": "3"})
    except httpx.RequestError:
        return {
            "local_running": False,
            "local_version": None,
            "local_write_supported": False,
            "local_api_enabled": False,
        }
    version = resp.headers.get("X-Zotero-Version") or None
    server_id = resp.headers.get("Zotero-Server-ID") or ""
    if resp.is_success:
        return {
            "local_running": True,
            "local_version": version,
            "local_write_supported": bool(server_id),
            "local_api_enabled": True,
        }
    local_disabled = resp.status_code == 403 and "local api is not enabled" in resp.text.lower()
    return {
        "local_running": True,
        "local_version": version,
        "local_write_supported": bool(server_id),
        "local_api_enabled": not local_disabled,
    }


def build_mismatch_warning(
    *,
    mode: str,
    web_pdf_strategy: str,
    desktop_sync_protocol: str,
    desktop_webdav_host: str | None,
    local_write_supported: bool,
    local_version: str | None,
) -> str | None:
    if mode != "web" or web_pdf_strategy != "zotero_storage":
        return None
    if desktop_sync_protocol == "webdav":
        host_hint = f"（{desktop_webdav_host}）" if desktop_webdav_host else ""
        if local_write_supported:
            ver = f" Zotero {local_version}" if local_version else "本机 Zotero"
            return (
                f"检测到本机 Zotero 正在使用 WebDAV{host_hint} 同步附件。"
                "通过 Web API 上传到 Zotero 官方云的 PDF 不会被 WebDAV 客户端拉取，"
                "打开会报「找不到文件」。"
                f"当前{ver}已支持本地写入，建议一键切换为「本地桌面端」模式，"
                "或在下方改用「WebDAV 直传」/「仅保存 PDF 链接」。"
            )
        return (
            f"检测到本机 Zotero 正在使用 WebDAV{host_hint} 同步附件。"
            "通过 Web API 上传到 Zotero 官方云的 PDF 不会被 WebDAV 客户端拉取，"
            "打开会报「找不到文件」。"
            "建议在下方将 PDF 附件策略改为「WebDAV 直传」或「仅保存公开 PDF 链接」。"
        )
    if desktop_sync_protocol == "disabled":
        if local_write_supported:
            return (
                "检测到本机 Zotero 已关闭文件同步。通过 Web API 上传的 PDF 不会自动下载到本地，"
                "打开会报「找不到文件」。"
                "建议切换为「本地桌面端」模式或改用「仅保存公开 PDF 链接」。"
            )
        return (
            "检测到本机 Zotero 已关闭文件同步。通过 Web API 上传的 PDF 不会自动下载到本地，"
            "打开会报「找不到文件」。"
            "建议将 PDF 附件策略改为「仅保存公开 PDF 链接」或在 Zotero 中开启同步。"
        )
    return None


def probe_zotero_diagnostics(settings: Settings, *, refresh: bool = False) -> dict[str, Any] | None:
    """Return local desktop + sync topology diagnostics in single-user mode."""
    if not settings.single_user_mode:
        return None
    cache_key = settings.zotero_local_base_url.rstrip("/")
    now = time.monotonic()
    raw: dict[str, Any] | None = None
    if not refresh:
        with _CACHE_LOCK:
            cached = _CACHE.get(cache_key)
            if cached and now - cached[0] < _CACHE_TTL_SECONDS:
                raw = dict(cached[1])
    if raw is None:
        http_info = _probe_local_http(settings.zotero_local_base_url)
        pref_info = read_local_zotero_sync_prefs()
        raw = {**http_info, **pref_info}
        with _CACHE_LOCK:
            _CACHE[cache_key] = (now, dict(raw))
    warning = build_mismatch_warning(
        mode=settings.zotero_mode,
        web_pdf_strategy=settings.zotero_web_pdf_strategy,
        desktop_sync_protocol=str(raw.get("desktop_sync_protocol") or "unknown"),
        desktop_webdav_host=raw.get("desktop_webdav_host"),
        local_write_supported=bool(raw.get("local_write_supported")),
        local_version=raw.get("local_version"),
    )
    return {
        "local_running": bool(raw.get("local_running")),
        "local_version": raw.get("local_version"),
        "local_write_supported": bool(raw.get("local_write_supported")),
        "local_api_enabled": bool(raw.get("local_api_enabled")),
        "desktop_sync_protocol": str(raw.get("desktop_sync_protocol") or "unknown"),
        "desktop_webdav_host": raw.get("desktop_webdav_host"),
        "mismatch_warning": warning,
    }
