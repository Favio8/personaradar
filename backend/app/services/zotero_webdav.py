"""Zotero-compatible WebDAV attachment storage client (<KEY>.zip + <KEY>.prop)."""

from __future__ import annotations

import io
import logging
import re
import time
import zipfile
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings
from app.services.safe_http import (
    ClosedConnectionPeerError,
    UnsafeUrlError,
    assert_public_http_url,
    assert_public_peer,
    build_public_http_client,
)
from app.services.zotero_client import ZoteroClientError

logger = logging.getLogger(__name__)
_KEY_RE = re.compile(r"^[A-Z0-9]{8}$")
_PROP_HASH_RE = re.compile(r"<hash>\s*([a-fA-F0-9]{32})\s*</hash>", re.I)
_MAX_RESPONSE_BYTES = 1024 * 1024  # 1 MiB


def _read_bounded_response(
    response: httpx.Response, *, max_bytes: int = _MAX_RESPONSE_BYTES
) -> bytes:
    length = response.headers.get("content-length")
    if length and length.strip().isdigit() and int(length.strip()) > max_bytes:
        raise ZoteroClientError("webdav_error", "WebDAV 响应体过大，已中止读取。")
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > max_bytes:
            raise ZoteroClientError("webdav_error", "WebDAV 响应体过大，已中止读取。")
        chunks.append(chunk)
    return b"".join(chunks)


def normalize_webdav_base_url(raw: str) -> str:
    """Validate and normalize a Zotero WebDAV root URL (ensuring trailing /zotero)."""
    text = (raw or "").strip()
    if not text:
        raise ZoteroClientError("webdav_unconfigured", "尚未配置 WebDAV 地址。")
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
        _ = parts.port
    except ValueError as exc:
        raise ZoteroClientError("webdav_invalid_url", "WebDAV 地址格式无效。") from exc
    if parts.scheme != "https":
        raise ZoteroClientError(
            "webdav_invalid_url",
            "为保护账号凭据，WebDAV 仅支持 HTTPS 地址（例如 https://app.koofr.net/dav/Koofr）。",
        )
    if parts.username or parts.password is not None or parts.query or parts.fragment:
        raise ZoteroClientError(
            "webdav_invalid_url", "WebDAV 地址中请勿包含用户名、密码或查询参数。"
        )
    if not parts.hostname:
        raise ZoteroClientError("webdav_invalid_url", "WebDAV 地址缺少主机名。")
    clean = text.rstrip("/")
    try:
        assert_public_http_url(clean, resolve=False)
    except UnsafeUrlError as exc:
        raise ZoteroClientError(
            "webdav_invalid_url", "WebDAV 地址必须为公网可访问的 HTTPS 服务。"
        ) from exc
    if not clean.casefold().endswith("/zotero"):
        clean = clean + "/zotero"
    return clean


def build_zotero_webdav_zip(filename: str, body: bytes) -> bytes:
    """Package a single PDF into the ZIP archive format expected by Zotero Desktop."""
    safe_name = PurePosixPath((filename or "").replace("\\", "/")).name
    if not safe_name or safe_name in {".", ".."}:
        safe_name = "paper.pdf"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(safe_name, body)
    return buf.getvalue()


def build_zotero_webdav_prop(checksum: str, mtime_ms: int) -> bytes:
    """Render Zotero's <KEY>.prop metadata XML."""
    xml = (
        f'<properties version="1"><mtime>{mtime_ms}</mtime>'
        f"<hash>{checksum.lower()}</hash></properties>"
    )
    return xml.encode("utf-8")


class ZoteroWebDAVClient:
    """Minimal, SSRF-guarded WebDAV client compatible with Zotero attachment sync."""

    def __init__(
        self,
        settings: Settings,
        *,
        timeout: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = normalize_webdav_base_url(settings.zotero_webdav_url)
        self.username = settings.zotero_webdav_username.strip()
        self.password = settings.zotero_webdav_password.get_secret_value()
        if not self.username or not self.password:
            raise ZoteroClientError(
                "webdav_unconfigured", "请先填写完整的 WebDAV 用户名和密码。"
            )
        self.timeout = timeout
        self.http = http_client

    def _auth(self) -> tuple[str, str]:
        return (self.username, self.password)

    def _request(
        self,
        method: str,
        url: str,
        *,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        if self.http is None:
            try:
                assert_public_http_url(url, resolve=True, trust_env=True)
            except UnsafeUrlError as exc:
                raise ZoteroClientError("webdav_invalid_url", "WebDAV 目标地址不安全。") from exc
        req_headers = {"User-Agent": "PersonaRadar/1.0", **(headers or {})}
        try:
            if self.http is not None:
                return self.http.request(
                    method,
                    url,
                    auth=self._auth(),
                    content=content,
                    headers=req_headers,
                    timeout=timeout or self.timeout,
                    follow_redirects=False,
                )
            with (
                build_public_http_client(
                    timeout or self.timeout, trust_env=True
                ) as client,
                client.stream(
                    method, url, auth=self._auth(), content=content, headers=req_headers
                ) as response,
            ):
                try:
                    assert_public_peer(response, trust_env=True)
                except UnsafeUrlError:
                    raise ZoteroClientError(
                        "webdav_invalid_url", "WebDAV 目标解析为内网或非法地址。"
                    ) from None
                except ClosedConnectionPeerError:
                    raise ZoteroClientError(
                        "webdav_invalid_url", "无法验证 WebDAV 服务器目标地址，已中止连接。"
                    ) from None
                body = _read_bounded_response(response)
                raw_headers = (
                    response.headers.multi_items()
                    if hasattr(response.headers, "multi_items")
                    else response.headers.items()
                )
                clean_headers = [
                    (key, value)
                    for key, value in raw_headers
                    if key.lower()
                    not in {"content-encoding", "content-length", "transfer-encoding"}
                ]
                return httpx.Response(
                    response.status_code,
                    headers=clean_headers,
                    content=body,
                    request=response.request,
                )
        except UnsafeUrlError:
            raise ZoteroClientError(
                "webdav_invalid_url", "WebDAV 目标解析为内网或非法地址。"
            ) from None
        except ZoteroClientError:
            raise
        except (httpx.RequestError, OSError) as exc:
            logger.warning(
                "Zotero WebDAV request failed method=%s host=%s error=%s",
                method,
                urlsplit(url).hostname,
                type(exc).__name__,
            )
            raise ZoteroClientError(
                "webdav_error", "无法连接 WebDAV 服务器，请检查网络或地址。", True
            ) from None

    @staticmethod
    def _raise_for_status(response: httpx.Response, *, context: str) -> None:
        code = response.status_code
        if code in {200, 201, 204, 207}:
            return
        if code == 401:
            raise ZoteroClientError(
                "webdav_unauthorized", "WebDAV 认证失败（401），请检查用户名和应用密码。"
            )
        if code == 403:
            raise ZoteroClientError(
                "webdav_forbidden", "WebDAV 拒绝访问（403），请确认目录写权限。"
            )
        if code == 404:
            raise ZoteroClientError(
                "webdav_not_found",
                f"WebDAV 路径不存在（404，{context}），请确认根路径正确。",
            )
        if code == 405:
            raise ZoteroClientError(
                "webdav_error", f"WebDAV 服务器不支持该操作（405，{context}）。"
            )
        if code in {413, 507}:
            raise ZoteroClientError("webdav_quota", "WebDAV 存储空间不足或超过单文件大小限制。")
        raise ZoteroClientError(
            "webdav_error",
            f"WebDAV {context}失败（HTTP {code}）。",
            retryable=code >= 500 or code in {408, 429},
        )

    def ensure_zotero_directory(self) -> None:
        """Verify /zotero/ exists on the WebDAV server, creating it via MKCOL if absent."""
        dir_url = self.base_url + "/"
        resp = self._request("PROPFIND", dir_url, headers={"Depth": "0"})
        if resp.status_code in {200, 204, 207}:
            return
        if resp.status_code in {401, 403}:
            self._raise_for_status(resp, context="目录检测")
        if resp.status_code == 404:
            mk = self._request("MKCOL", dir_url)
            if mk.status_code in {200, 201, 204, 405}:
                return
            self._raise_for_status(mk, context="创建 zotero 目录")
            return
        # Fallback for WebDAV servers that reject PROPFIND with 405/501: try HEAD/OPTIONS.
        if resp.status_code in {405, 501}:
            probe = self._request("OPTIONS", dir_url)
            if probe.status_code in {200, 204}:
                return
            self._raise_for_status(probe, context="目录检测")
            return
        self._raise_for_status(resp, context="目录检测")

    def test_connection(self) -> dict[str, str]:
        """Verify WebDAV authentication and /zotero directory readiness."""
        self.ensure_zotero_directory()
        host = urlsplit(self.base_url).hostname or self.base_url
        return {
            "detail": f"WebDAV 已连接（{host}），/zotero 目录可访问。",
            "resolved_url": self.base_url,
        }

    def attachment_matches(self, key: str, checksum: str) -> bool:
        if not _KEY_RE.fullmatch(key):
            return False
        resp = self._request("GET", f"{self.base_url}/{key}.prop")
        if resp.status_code == 404:
            return False
        if resp.status_code in {401, 403}:
            self._raise_for_status(resp, context="校验附件属性")
        if not resp.is_success:
            return False
        match = _PROP_HASH_RE.search(resp.text)
        return bool(match and match.group(1).casefold() == checksum.casefold())

    def upload_attachment(
        self,
        *,
        key: str,
        filename: str,
        body: bytes,
        checksum: str,
        mtime_ms: int | None = None,
    ) -> None:
        if not _KEY_RE.fullmatch(key):
            raise ZoteroClientError("webdav_error", "无效的 Zotero 附件标识。")
        if self.attachment_matches(key, checksum):
            return
        zip_bytes = build_zotero_webdav_zip(filename, body)
        prop_bytes = build_zotero_webdav_prop(checksum, mtime_ms or int(time.time() * 1000))
        zip_url = f"{self.base_url}/{key}.zip"
        prop_url = f"{self.base_url}/{key}.prop"

        put_zip = self._request(
            "PUT",
            zip_url,
            content=zip_bytes,
            headers={"Content-Type": "application/zip"},
            timeout=60.0,
        )
        if put_zip.status_code in {404, 409}:
            self.ensure_zotero_directory()
            put_zip = self._request(
                "PUT",
                zip_url,
                content=zip_bytes,
                headers={"Content-Type": "application/zip"},
                timeout=60.0,
            )
        self._raise_for_status(put_zip, context="上传 PDF 压缩包")

        put_prop = self._request(
            "PUT",
            prop_url,
            content=prop_bytes,
            headers={"Content-Type": "application/xml; charset=utf-8"},
            timeout=30.0,
        )
        if not put_prop.is_success and put_prop.status_code not in {200, 201, 204}:
            # Roll back orphan zip so WebDAV stays clean.
            self.delete_attachment(key)
            self._raise_for_status(put_prop, context="上传附件元数据")

        if not self.attachment_matches(key, checksum):
            raise ZoteroClientError(
                "readback_mismatch", "WebDAV 附件已上传，但回读校验未确认，请重试。", True
            )

    def delete_attachment(self, key: str) -> None:
        if not _KEY_RE.fullmatch(key):
            return
        for suffix in (".prop", ".zip"):
            try:
                self._request("DELETE", f"{self.base_url}/{key}{suffix}", timeout=15.0)
            except ZoteroClientError:
                continue
