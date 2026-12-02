"""Zotero v3 collection, metadata and reading-note operations."""

import hashlib
import html
import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings
from app.db.models import Paper, PaperSummary
from app.services.content_events import canonical_content_url
from app.services.direction_papers import arxiv_base, normalize_arxiv, normalize_doi


class ZoteroClientError(RuntimeError):
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


def _arxiv_url_id(url: str) -> str:
    if urlsplit(url).hostname in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
        return arxiv_base(normalize_arxiv(urlsplit(url).path) or "")
    return ""


def normalize_paper_identifiers(paper: Paper) -> dict[str, str]:
    url = canonical_content_url(paper.url)
    arxiv = _arxiv_url_id(url)
    if paper.source == "arxiv":
        arxiv = arxiv_base(normalize_arxiv(paper.external_id) or arxiv)
    doi = normalize_doi(paper.doi or "") or ""
    if not doi and urlsplit(url).hostname in {"doi.org", "dx.doi.org"}:
        doi = normalize_doi(url) or ""
    return {
        "doi": doi,
        "arxiv_id": arxiv,
        "canonical_url": f"https://arxiv.org/abs/{arxiv}"
        if arxiv
        else (f"https://doi.org/{doi}" if doi else url),
        "source_key": f"{paper.source}:{paper.external_id}",
    }


def build_collection_tree(
    raw_collections: list[dict[str, Any]], *, can_write: bool
) -> list[dict[str, Any]]:
    nodes = {}
    for raw in raw_collections:
        data = raw["data"]
        key = raw["key"]
        nodes[key] = {
            "key": key,
            "name": data["name"],
            "parent_key": data.get("parentCollection") or None,
            "can_write": can_write,
        }
    for key, node in nodes.items():
        names, seen = [], set()
        current = key
        while current in nodes and current not in seen:
            seen.add(current)
            names.append(nodes[current]["name"])
            current = nodes[current]["parent_key"]
        node["path"] = " / ".join(reversed(names))
    return sorted(nodes.values(), key=lambda node: node["path"])


def build_parent_item_payload(
    paper: Paper, collection_key: str, *, item_type: str | None = None
) -> dict[str, Any]:
    ids = normalize_paper_identifiers(paper)
    preprint = paper.source == "arxiv" or ids["arxiv_id"] or not ids["doi"]
    kind = item_type or ("preprint" if preprint else "journalArticle")
    creators = []
    for author in paper.authors or []:
        if "," in author:
            last, first = author.split(",", 1)
        else:
            first, _, last = author.strip().rpartition(" ")
        creators.append(
            {"creatorType": "author", "firstName": first.strip(), "lastName": last.strip()}
        )
    extra = [f"PersonaRadar: {ids['source_key']}"]
    if ids["arxiv_id"]:
        extra.append(f"arXiv: {ids['arxiv_id']}")
    payload = {
        "itemType": kind,
        "title": paper.title,
        "abstractNote": paper.abstract,
        "date": paper.published_at.date().isoformat(),
        "creators": creators,
        "url": ids["canonical_url"],
        "collections": [collection_key],
        "tags": [{"tag": tag} for tag in paper.categories or []],
    }
    if ids["doi"]:
        if kind in {"preprint", "journalArticle", "conferencePaper"}:
            payload["DOI"] = ids["doi"]
        else:
            extra.append(f"DOI: {ids['doi']}")
    payload["extra"] = "\n".join(extra)
    return payload


def render_child_note_html(
    paper: Paper, summary: PaperSummary | None, decision_snapshot: dict[str, Any] | None
) -> tuple[str, str]:
    snapshot = decision_snapshot or {}
    saved_note = snapshot.get("local_note_html")
    if isinstance(saved_note, str) and saved_note:
        return saved_note, hashlib.sha256(saved_note.encode()).hexdigest()[:16]
    decision = snapshot.get("decision", snapshot)
    sections = [
        ("中文精读摘要", [decision.get("summary_zh") or (summary.summary_zh if summary else "")]),
        (
            "核心方法与贡献",
            [
                decision.get("core_method") or (summary.method if summary else ""),
                *(decision.get("key_results") or (summary.contributions if summary else []) or []),
            ],
        ),
        (
            "精读理由与课题结合点",
            [decision.get("must_read_reason"), *decision.get("topic_fit", [])],
        ),
        (
            "原文定位证据",
            [
                " · ".join(
                    f"{label} {entry[field]}"
                    for label, field in (
                        ("来源", "source_id"),
                        ("页码", "page"),
                        ("位置", "locator"),
                        ("观察", "observed"),
                    )
                    if entry.get(field) is not None
                )
                for entry in decision.get("evidence", [])
            ],
        ),
        (
            "质检理由与模型版本",
            [
                decision.get("critic_reason"),
                summary.model if summary else "",
                *(
                    f"{key}: {snapshot[key]}"
                    for key in ("text_model", "vision_model", "critic_model", "policy_version")
                    if snapshot.get(key)
                ),
            ],
        ),
    ]
    parts = [f"<h1>{html.escape(paper.title)}</h1>"]
    for heading, values in sections:
        parts.append(f"<h2>{heading}</h2>")
        parts.extend(f"<p>{html.escape(str(v))}</p>" for v in values if v)
    note = "".join(parts)
    return note, hashlib.sha256(note.encode()).hexdigest()[:16]


def _status_error(status: int, missing: str) -> ZoteroClientError:
    code = {
        401: "unauthorized",
        403: "no_write_permission",
        404: missing,
        412: "version_conflict",
    }.get(status, "upstream_error")
    return ZoteroClientError(
        code,
        f"Zotero 请求失败（HTTP {status}）",
        status >= 500 or status in {408, 412, 429} or code == "readback_mismatch",
    )


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ZoteroClientError("upstream_error", "Zotero 返回无效 JSON", True) from None


class ZoteroClient:
    def __init__(
        self,
        settings: Settings,
        *,
        local_api_key: str | None = None,
        local_server_id: str | None = None,
        timeout: float = 15.0,
        http_client: httpx.Client | None = None,
    ):
        self.mode = settings.zotero_mode
        self.local_base = settings.zotero_local_base_url.rstrip("/")
        self.server_id = local_server_id or ""
        self.key = (
            settings.zotero_api_key.get_secret_value()
            if self.mode == "web"
            else local_api_key or ""
        )
        self.library_id = (
            settings.zotero_library_id if self.mode == "web" else self.server_id or "0"
        )
        self.base = (
            f"https://api.zotero.org/users/{self.library_id}"
            if self.mode == "web"
            else f"{self.local_base}/api/users/0"
        )
        self.http = http_client
        self.timeout = timeout

    def _request(
        self, method: str, url: str, *, missing: str = "upstream_error", **kwargs: Any
    ) -> httpx.Response:
        if self.mode == "disabled":
            raise ZoteroClientError("zotero_disabled", "Zotero 导出已关闭")
        headers = {"Zotero-API-Version": "3", **kwargs.pop("headers", {})}
        if self.mode == "web" and not (self.key and self.library_id):
            raise ZoteroClientError("unauthorized", "尚未配置 Zotero Web 库和密钥")
        if self.key and (self.mode == "web" or method != "GET"):
            headers["Zotero-API-Key"] = self.key
        if self.mode == "local" and self.server_id and method != "GET":
            headers["Zotero-Server-ID"] = self.server_id
        if (
            self.mode == "local"
            and method != "GET"
            and not url.endswith("/local/authorize")
            and not (self.server_id and self.key)
        ):
            raise ZoteroClientError("unauthorized", "请先授权桌面端写入")
        try:
            if self.http is None:
                with httpx.Client(timeout=self.timeout, trust_env=False) as client:
                    response = client.request(method, url, headers=headers, **kwargs)
            else:
                response = self.http.request(
                    method, url, headers=headers, follow_redirects=False, **kwargs
                )
        except httpx.RequestError:
            code = "desktop_offline" if self.mode == "local" else "upstream_error"
            raise ZoteroClientError(code, "无法连接 Zotero", True) from None
        if not response.is_success:
            if (self.mode == "local" and response.status_code == 403
                    and "local api is not enabled" in response.text.lower()):
                raise ZoteroClientError(
                    "local_api_disabled",
                    "Zotero 已启动。请在 Zotero → 设置 → 高级中开启"
                    "「允许本机上的其他应用程序与 Zotero 通信」，然后重新检测。",
                )
            if response.status_code == 405 and self.mode == "local" and method != "GET":
                raise ZoteroClientError("unsupported_local_write", "桌面端不支持指定目录写入")
            raise _status_error(response.status_code, missing)
        return response

    def authorize_local(self, app_name: str = "PersonaRadar") -> tuple[str, str]:
        if self.mode != "local":
            raise ZoteroClientError("unsupported_local_write", "需要使用本地模式")
        if not self.server_id:
            response = self._request(
                "GET", self.local_base + "/api/", missing="unsupported_local_write"
            )
            self.server_id = response.headers.get("Zotero-Server-ID", "")
        if not self.server_id:
            raise ZoteroClientError("unsupported_local_write", "桌面端未提供服务器标识")
        response = self._request(
            "POST",
            self.local_base + "/api/local/authorize",
            json={"appName": app_name},
            missing="unsupported_local_write",
            timeout=60,
        )
        authorization = _json(response)
        key = authorization.get("key")
        if not isinstance(key, str) or not key:
            raise ZoteroClientError("unauthorized", "桌面端未授予写凭据")
        if authorization.get("remember") is False:
            raise ZoteroClientError(
                "unauthorized",
                "本次授权只覆盖一次写入。请重新授权并选择「始终允许」，以便保存条目和阅读笔记。",
            )
        self.key = key
        self.library_id = self.server_id
        return key, self.server_id

    def probe_connector_capability(self) -> dict[str, Any]:
        if self.mode != "local":
            raise ZoteroClientError("unsupported_local_write", "需要使用本地模式")
        self._request("GET", self.local_base + "/connector/ping")
        return {"explicit_collection_supported": False, "reason_code": "unsupported_local_write"}

    def _pages(self, path: str) -> Iterator[dict[str, Any]]:
        start = 0
        while True:
            response = self._request("GET", self.base + path, params={"start": start, "limit": 100})
            rows = _json(response)
            if not isinstance(rows, list):
                raise ZoteroClientError("upstream_error", "Zotero 列表格式无效", True)
            yield from rows
            if not rows or "next" not in response.links:
                return
            start += len(rows)

    def list_collections(self) -> dict[str, Any]:
        if self.mode == "disabled":
            return {
                "mode": "disabled",
                "library_id": "",
                "authorized": False,
                "can_write": False,
                "reason_code": "zotero_disabled",
                "items": [],
            }
        supports_local_write = False
        if self.mode == "local":
            response = self._request("GET", self.local_base + "/api/")
            server_id = response.headers.get("Zotero-Server-ID")
            supports_local_write = bool(server_id)
            authorized = writable = bool(self.key and server_id and self.server_id == server_id)
        else:
            access = _json(self._request("GET", "https://api.zotero.org/keys/current"))
            authorized = str(access.get("userID")) == self.library_id
            rights = access.get("access", {}).get("user", {})
            writable = authorized and bool(rights.get("library") and rights.get("write"))
        rows = list(self._pages("/collections"))
        reason = None if writable else ("no_write_permission" if authorized else "unauthorized")
        if self.mode == "local" and not supports_local_write:
            reason = "unsupported_local_write"
        return {
            "mode": self.mode,
            "library_id": self.library_id,
            "authorized": authorized,
            "can_read": True,
            "can_write": writable,
            "reason_code": reason,
            "items": build_collection_tree(rows, can_write=writable),
        }

    def find_existing_parent(self, identifiers: dict[str, str]) -> dict[str, Any] | None:
        # Web quicksearch does not index all DOI/URL/Extra fields. Inspect top-level data.
        for item in self._pages("/items/top"):
            data = item["data"]
            if data.get("itemType") in {"attachment", "note", "annotation"}:
                continue
            extra = data.get("extra", "")
            url = canonical_content_url(data.get("url", ""))
            doi_line = re.search(r"^DOI:\s*(\S+)", extra, re.I | re.M)
            arxiv_line = re.search(r"^arXiv:\s*(\S+)", extra, re.I | re.M)
            doi = normalize_doi(data.get("DOI") or (doi_line[1] if doi_line else ""))
            if not doi and urlsplit(url).hostname in {"doi.org", "dx.doi.org"}:
                doi = normalize_doi(url)
            arxiv = _arxiv_url_id(url) or arxiv_base(
                normalize_arxiv(arxiv_line[1] if arxiv_line else data.get("archiveID", "")) or ""
            )
            if (
                (doi and doi == identifiers["doi"])
                or (arxiv and arxiv == identifiers["arxiv_id"])
                or (url and url == identifiers["canonical_url"])
                or f"PersonaRadar: {identifiers['source_key']}" in extra.splitlines()
            ):
                return item
        return None

    def _create(self, data: dict[str, Any], token: str) -> str:
        result = _json(
            self._request(
                "POST", self.base + "/items", json=[data], headers={"Zotero-Write-Token": token}
            )
        )
        if result.get("failed"):
            raise _status_error(int(result["failed"]["0"]["code"]), "collection_not_found")
        key = result.get("successful", {}).get("0", {}).get("key")
        if not isinstance(key, str) or not key:
            raise ZoteroClientError("upstream_error", "Zotero 未返回写入回执", True)
        return key

    def ensure_parent_in_collection(
        self, *, paper: Paper, collection_key: str, write_token: str
    ) -> str:
        existing = self.find_existing_parent(normalize_paper_identifiers(paper))
        if existing is None:
            return self._create(build_parent_item_payload(paper, collection_key), write_token)
        key = str(existing["key"])
        collections = existing["data"]["collections"]
        if collection_key not in collections:
            self._request(
                "PATCH",
                self.base + "/items/" + key,
                headers={"If-Unmodified-Since-Version": str(existing["version"])},
                json={"collections": [*collections, collection_key]},
            )
        return key

    def create_child_note(self, *, parent_item_key: str, note_html: str, write_token: str) -> str:
        # Version zero makes a retry create-only even after the server forgets the token.
        alphabet = "23456789ABCDEFGHIJKLMNPQRSTUVWXYZ"
        digest = hashlib.sha256(write_token.encode()).digest()
        key = "".join(alphabet[byte % len(alphabet)] for byte in digest[:8])
        payload = {
            "itemType": "note",
            "parentItem": parent_item_key,
            "note": note_html,
            "key": key,
            "version": 0,
        }
        try:
            return self._create(payload, write_token)
        except ZoteroClientError as exc:
            if exc.code != "version_conflict":
                raise
            # The previous POST may have committed before its response reached us.
            response = self._request("GET", self.base + "/items/" + key, missing="version_conflict")
            data = _json(response).get("data", {})
            if (
                data.get("itemType") == "note"
                and data.get("parentItem") == parent_item_key
                and data.get("note") == note_html
            ):
                return key
            raise

    def verify_readback(self, *, item_key: str, collection_key: str, note_key: str) -> None:
        def read(key: str) -> dict[str, Any]:
            payload = _json(
                self._request("GET", self.base + "/items/" + key, missing="readback_mismatch")
            )
            data = payload.get("data") if isinstance(payload, dict) else None
            return data if isinstance(data, dict) else {}

        if collection_key not in read(item_key).get("collections", []):
            raise ZoteroClientError("readback_mismatch", "父条目回读缺少目标目录", True)
        note = read(note_key)
        if note.get("itemType") != "note" or note.get("parentItem") != item_key:
            raise ZoteroClientError("readback_mismatch", "子笔记回读未关联目标论文", True)
