"""Zotero v3 collection, metadata and reading-note operations."""

import hashlib
import html
import json
import logging
import re
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core.config import Settings
from app.db.models import Paper, PaperSummary
from app.services.content_events import canonical_content_url
from app.services.direction_papers import arxiv_base, normalize_arxiv, normalize_doi
from app.services.safe_http import UnsafeUrlError, assert_public_peer, safe_article_url

logger = logging.getLogger(__name__)
PDF_TITLE = "PersonaRadar 全文 PDF"
PDF_FILENAME = "full-text.pdf"
# Official Zotero Web storage endpoints: AWS S3 buckets, Zotero's GeoIP attachment proxy
# (files.zotero.net, used e.g. for CN clients), and first-party zotero.org storage domains.
_WEB_UPLOAD_EXACT_HOSTS = frozenset({"s3.amazonaws.com", "files.zotero.net", "zotero.org"})
_WEB_UPLOAD_HOST_SUFFIXES = (".amazonaws.com", ".zotero.net", ".zotero.org")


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


def _dedupe_evidence_entries(entries: list[Any]) -> list[dict[str, Any]]:
    seen: set[tuple[str, Any, str, str]] = set()
    cleaned: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        obs = " ".join(str(entry.get("observed") or "").split()).strip()
        if not obs:
            continue
        key = (
            str(entry.get("source_id") or ""),
            entry.get("page"),
            str(entry.get("locator") or ""),
            obs.casefold(),
        )
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(entry)
    return cleaned


def render_child_note_html(
    paper: Paper, summary: PaperSummary | None, decision_snapshot: dict[str, Any] | None
) -> tuple[str, str]:
    snapshot = decision_snapshot or {}
    saved_note = snapshot.get("local_note_html")
    if isinstance(saved_note, str) and saved_note:
        return saved_note, hashlib.sha256(saved_note.encode()).hexdigest()[:16]
    decision = snapshot.get("decision", snapshot)
    deep_note = snapshot.get("deep_note") if isinstance(snapshot.get("deep_note"), dict) else None
    comparisons = (
        snapshot.get("table_comparisons")
        if isinstance(snapshot.get("table_comparisons"), list)
        else []
    )
    parts = [f"<h1>{html.escape(paper.title)}</h1>"]

    def _add_list(items: list[str]) -> None:
        clean = [str(x).strip() for x in items if str(x or "").strip()]
        if clean:
            parts.append("<ul>" + "".join(f"<li>{html.escape(v)}</li>" for v in clean) + "</ul>")

    if deep_note:
        if deep_note.get("one_liner"):
            parts.append(f"<blockquote>{html.escape(str(deep_note['one_liner']))}</blockquote>")
        parts.append("<h2>一、研究痛点与核心摘要</h2>")
        if deep_note.get("problem_statement"):
            parts.append(f"<p>{html.escape(str(deep_note['problem_statement']))}</p>")
        summary_zh = decision.get("summary_zh") or (summary.summary_zh if summary else "")
        if summary_zh:
            parts.append(f"<p>{html.escape(str(summary_zh))}</p>")

        parts.append("<h2>二、方法框架拆解</h2>")
        core_method = decision.get("core_method") or (summary.method if summary else "")
        if core_method:
            parts.append(f"<p><strong>核心方法：</strong>{html.escape(str(core_method))}</p>")
        _add_list(list(deep_note.get("method_breakdown") or []))
        captions = list(deep_note.get("figure_captions") or [])
        if captions:
            parts.append("<h3>关键图表索引</h3>")
            _add_list(captions)

        parts.append("<h2>三、实验设置与核心结论（含 1B 视觉核验）</h2>")
        if deep_note.get("experimental_setup"):
            setup_html = html.escape(str(deep_note["experimental_setup"]))
            parts.append(f"<p><strong>实验设置：</strong>{setup_html}</p>")
        if comparisons:
            comp_rows: list[str] = []
            for c in comparisons:
                if not isinstance(c, dict):
                    continue
                page_val = c.get("page")
                loc_prefix = f"P.{page_val} " if page_val else ""
                loc_cell = html.escape(f"{loc_prefix}{c.get('locator') or ''}")
                metric_cell = html.escape(str(c.get("metric") or ""))
                ours_cell = (
                    f"{html.escape(str(c.get('ours_row') or ''))}："
                    f"{html.escape(str(c.get('ours_value') or ''))}"
                )
                base_cell = (
                    f"{html.escape(str(c.get('baseline_row') or ''))}："
                    f"{html.escape(str(c.get('baseline_value') or ''))}"
                )
                delta_cell = html.escape(str(c.get("delta") or "—"))
                comp_rows.append(
                    f"<tr><td>{loc_cell}</td><td>{metric_cell}</td>"
                    f"<td><strong>{ours_cell}</strong></td>"
                    f"<td>{base_cell}</td><td>{delta_cell}</td></tr>"
                )
            if comp_rows:
                rows_html = "".join(comp_rows)
                parts.append(
                    "<table><thead><tr><th>位置</th><th>指标</th><th>本文方法（核验）</th>"
                    "<th>对比基线（核验）</th><th>差值</th></tr></thead>"
                    f"<tbody>{rows_html}</tbody></table>"
                )
        _add_list(list(deep_note.get("main_findings") or decision.get("key_results") or []))

        parts.append("<h2>四、课题结合点与可借鉴启发</h2>")
        if decision.get("must_read_reason"):
            parts.append(f"<p>{html.escape(str(decision['must_read_reason']))}</p>")
        _add_list(list(deep_note.get("direction_takeaways") or []))
        topics = [str(t).strip() for t in decision.get("topic_fit", []) if str(t or "").strip()]
        if topics:
            topics_html = html.escape(" · ".join(topics))
            parts.append(f"<p><strong>命中方向术语：</strong>{topics_html}</p>")

        lims = list(deep_note.get("limitations") or [])
        if lims:
            parts.append("<h2>五、局限性与边界</h2>")
            _add_list(lims)
    else:
        summary_text = decision.get("summary_zh") or (summary.summary_zh if summary else "")
        method_text = decision.get("core_method") or (summary.method if summary else "")
        results_list = (
            decision.get("key_results")
            or (summary.contributions if summary else [])
            or []
        )
        sections = [
            ("中文精读摘要", [summary_text]),
            ("核心方法与贡献", [method_text, *results_list]),
            (
                "精读理由与课题结合点",
                [decision.get("must_read_reason"), *decision.get("topic_fit", [])],
            ),
        ]
        for heading, values in sections:
            parts.append(f"<h2>{heading}</h2>")
            parts.extend(f"<p>{html.escape(str(v))}</p>" for v in values if v)

    ev_entries = _dedupe_evidence_entries(list(decision.get("evidence") or []))
    parts.append("<h2>原文定位证据</h2>")
    if deep_note:
        visual_ev = [e for e in ev_entries if e.get("source_id") != "abstract"]
        abstract_ev = [e for e in ev_entries if e.get("source_id") == "abstract"]
        if visual_ev:
            parts.append("<h3>PDF 图表视觉核验读数</h3>")
            _add_list(
                [
                    f"第 {e['page']} 页 · {e.get('locator') or ''} · {e['observed']}"
                    if e.get("page") is not None
                    else f"{e.get('locator') or ''} · {e['observed']}"
                    for e in visual_ev
                ]
            )
        if abstract_ev:
            parts.append("<h3>摘要原文依据</h3>")
            _add_list([str(e["observed"]) for e in abstract_ev])
    else:
        for entry in ev_entries:
            line = " · ".join(
                f"{label} {entry[field]}"
                for label, field in (
                    ("来源", "source_id"),
                    ("页码", "page"),
                    ("位置", "locator"),
                    ("观察", "observed"),
                )
                if entry.get(field) is not None
            )
            if line:
                parts.append(f"<p>{html.escape(line)}</p>")

    audit_lines = [
        decision.get("critic_reason"),
        summary.model if summary else "",
        *(
            f"{key}: {snapshot[key]}"
            for key in ("text_model", "vision_model", "critic_model", "policy_version")
            if snapshot.get(key)
        ),
    ]
    parts.append("<h2>质检理由与模型版本</h2>")
    parts.extend(f"<p>{html.escape(str(v))}</p>" for v in audit_lines if v)
    note = "".join(parts)
    return note, hashlib.sha256(note.encode()).hexdigest()[:16]


def _status_error(status: int, missing: str) -> ZoteroClientError:
    if status == 413:
        return ZoteroClientError("upstream_error", "Zotero 存储空间不足或文件超过上传上限")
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


def _client_item_key(write_token: str) -> str:
    alphabet = "23456789ABCDEFGHIJKLMNPQRSTUVWXYZ"
    digest = hashlib.sha256(write_token.encode()).digest()
    return "".join(alphabet[byte % len(alphabet)] for byte in digest[:8])


def _published_note_matches(saved: Any, draft: str) -> bool:
    if saved == draft:
        return True
    if not isinstance(saved, str):
        return False
    # Zotero's editor can wrap and reserialize a note as it is saved.
    wrapped = re.fullmatch(r'<div data-schema-version="\d+">(.*)</div>', saved.strip(), re.S)
    if not wrapped:
        return False
    body = re.sub(r">\r?\n(?=<)", ">", wrapped[1].strip())
    body = re.sub(r'(<a href="[^"]*") rel="noopener noreferrer nofollow"', r"\1", body)
    return html.unescape(body) == html.unescape(draft)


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
                with httpx.Client(timeout=self.timeout, trust_env=self.mode == "web") as client:
                    response = client.request(method, url, headers=headers, **kwargs)
            else:
                response = self.http.request(
                    method, url, headers=headers, follow_redirects=False, **kwargs
                )
        except httpx.RequestError as exc:
            logger.warning(
                "Zotero request failed mode=%s method=%s host=%s error=%s",
                self.mode, method, httpx.URL(url).host, exc.__class__.__name__,
            )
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
            if data.get("deleted") or data.get("itemType") in {"attachment", "note", "annotation"}:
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
        self, *, paper: Paper, collection_key: str, write_token: str,
        known_item_key: str | None = None,
    ) -> str:
        existing = None
        if known_item_key:
            try:
                known = _json(self._request(
                    "GET", self.base + "/items/" + known_item_key, missing="readback_mismatch",
                ))
            except ZoteroClientError as exc:
                if exc.code != "readback_mismatch":
                    raise
            else:
                data = known.get("data", {})
                if not data.get("deleted") and isinstance(data.get("collections"), list):
                    existing = known
        if existing is None:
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
        key = _client_item_key(write_token)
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
                and _published_note_matches(data.get("note"), note_html)
            ):
                return key
            raise

    def update_generated_child_note(
        self, *, key: str, parent_item_key: str, original_html: str, note_html: str
    ) -> bool:
        """Reuse an unchanged generated note without overwriting the reader's edits."""
        url = self.base + "/items/" + key

        def read_child() -> tuple[dict[str, Any], int | None]:
            try:
                item = _json(self._request("GET", url, missing="readback_mismatch"))
            except ZoteroClientError as exc:
                if exc.code != "readback_mismatch":
                    raise
                return {}, None
            data = item.get("data", {})
            if (
                data.get("itemType") != "note"
                or data.get("parentItem") != parent_item_key
                or data.get("deleted")
            ):
                return {}, None
            return data, item.get("version")

        data, version = read_child()
        if _published_note_matches(data.get("note"), note_html):
            return True
        if not isinstance(version, int) or not _published_note_matches(
            data.get("note"), original_html,
        ):
            return False
        try:
            self._request(
                "PATCH",
                url,
                headers={"If-Unmodified-Since-Version": str(version)},
                json={"note": note_html},
            )
        except ZoteroClientError as exc:
            if exc.code != "version_conflict":
                raise
            data, _ = read_child()
            return _published_note_matches(data.get("note"), note_html)
        return True

    @staticmethod
    def _is_pdf_child(data: dict[str, Any], parent_item_key: str) -> bool:
        return (
            data.get("itemType") == "attachment"
            and data.get("parentItem") == parent_item_key
            and data.get("linkMode") in {"imported_file", "imported_url"}
            and data.get("contentType") == "application/pdf"
            and not data.get("deleted")
        )

    def _read_item(self, key: str, *, missing: str = "readback_mismatch") -> dict[str, Any]:
        payload = _json(self._request("GET", self.base + "/items/" + key, missing=missing))
        data = payload.get("data") if isinstance(payload, dict) else None
        return data if isinstance(data, dict) else {}

    def web_item_url(self, key: str) -> str:
        payload = _json(self._request(
            "GET", self.base + "/items/" + key, missing="readback_mismatch",
        ))
        links = payload.get("links") if isinstance(payload, dict) else None
        alternate = links.get("alternate") if isinstance(links, dict) else None
        link = alternate.get("href") if isinstance(alternate, dict) else None
        if not isinstance(link, str):
            raise ZoteroClientError("readback_mismatch", "Zotero 未提供有效的在线条目地址")
        parts = urlsplit(link)
        if (
            parts.scheme != "https"
            or parts.netloc not in {"www.zotero.org", "zotero.org"}
            or not parts.path.endswith("/items/" + key)
        ):
            raise ZoteroClientError("readback_mismatch", "Zotero 未提供有效的在线条目地址")
        return link

    def find_stored_pdf(
        self, parent_item_key: str, *, source_urls: set[str], checksum: str | None = None
    ) -> tuple[str, str] | None:
        for child in self._pages(f"/items/{parent_item_key}/children"):
            data = child.get("data", {})
            if not isinstance(data, dict) or not self._is_pdf_child(data, parent_item_key):
                continue
            key, md5 = child.get("key"), data.get("md5")
            if not isinstance(key, str) or not isinstance(md5, str) or not re.fullmatch(
                r"[a-fA-F0-9]{32}", md5
            ):
                continue
            if (
                (checksum and md5.casefold() == checksum)
                or data.get("title") == PDF_TITLE
                or data.get("url") in source_urls
            ):
                return key, md5.casefold()
        return None

    def stored_pdf_matches(self, key: str, parent_item_key: str, checksum: str) -> bool:
        try:
            data = self._read_item(key)
        except ZoteroClientError as exc:
            if exc.code == "readback_mismatch":
                return False
            raise
        return (
            self._is_pdf_child(data, parent_item_key)
            and str(data.get("md5")).casefold() == checksum
        )

    def ensure_pdf_attachment(
        self, *, parent_item_key: str, source_url: str, write_token: str
    ) -> str:
        key = _client_item_key(write_token)
        try:
            url = safe_article_url(source_url) or ""
        except ValueError:
            url = ""
        payload = {
            "itemType": "attachment",
            "parentItem": parent_item_key,
            "title": PDF_TITLE,
            "linkMode": "imported_url" if url else "imported_file",
            "contentType": "application/pdf",
            "charset": "",
            "filename": PDF_FILENAME,
            "url": url,
            "key": key,
            "version": 0,
        }
        try:
            return self._create(payload, write_token)
        except ZoteroClientError as exc:
            if exc.code != "version_conflict":
                raise
            data = self._read_item(key, missing="version_conflict")
            if self._is_pdf_child(data, parent_item_key) and data.get("title") == PDF_TITLE:
                return key
            raise

    def _valid_upload_target(self, url: str, upload_key: str) -> bool:
        try:
            target = urlsplit(url)
            local = urlsplit(self.local_base)
            port = target.port
        except ValueError:
            return False
        if target.username or target.password is not None or target.fragment:
            return False
        if self.mode == "local":
            loopback = {"localhost", "127.0.0.1", "::1"}
            return (
                target.scheme == local.scheme == "http"
                and target.hostname in loopback
                and local.hostname in loopback
                and port == local.port
                and not target.query
                and target.path == f"/api/local/uploads/{upload_key}"
            )
        host = (target.hostname or "").rstrip(".").casefold()
        return (
            target.scheme == "https"
            and port in (None, 443)
            and (
                host in _WEB_UPLOAD_EXACT_HOSTS
                or any(host.endswith(suffix) for suffix in _WEB_UPLOAD_HOST_SUFFIXES)
            )
        )

    def _post_pdf_bytes(self, url: str, body: bytes, content_type: str) -> None:
        headers = {"Content-Type": content_type}
        trust_env = self.mode == "web"

        def check_peer(response: httpx.Response) -> None:
            # The peer address is only readable while the connection is open, so this
            # must run before the client context closes the socket.
            if self.mode != "web":
                return
            try:
                assert_public_peer(response, trust_env=trust_env)
            except UnsafeUrlError:
                raise ZoteroClientError(
                    "upstream_error", "Zotero 未提供有效的 PDF 上传地址"
                ) from None

        try:
            if self.http is not None:
                response = self.http.post(
                    url, content=body, headers=headers, timeout=60, follow_redirects=False
                )
                check_peer(response)
                status_code = response.status_code
            else:
                with httpx.Client(
                    timeout=60, trust_env=trust_env, follow_redirects=False
                ) as client:
                    if hasattr(client, "stream"):
                        with client.stream("POST", url, content=body, headers=headers) as response:
                            check_peer(response)
                            response.read()
                            status_code = response.status_code
                    else:
                        response = client.post(url, content=body, headers=headers)
                        check_peer(response)
                        status_code = response.status_code
        except (httpx.RequestError, OSError):
            raise ZoteroClientError(
                "upstream_error", "PDF 文件上传连接中断，请重试", True
            ) from None
        if status_code not in {200, 201, 204}:
            raise _status_error(status_code, "upstream_error")

    def upload_pdf(self, *, key: str, parent_item_key: str, body: bytes, checksum: str) -> None:
        if self.stored_pdf_matches(key, parent_item_key, checksum):
            return
        path = self.base + "/items/" + key + "/file"
        headers = {"If-None-Match": "*"}
        try:
            reply = self._request(
                "POST", path, headers=headers, data={
                    "md5": checksum, "filename": PDF_FILENAME, "filesize": len(body),
                    "mtime": int(time.time() * 1000),
                },
            )
            authorization = _json(reply)
            if not isinstance(authorization, dict):
                raise ZoteroClientError("upstream_error", "Zotero 返回了无效的上传回执", True)
            if not authorization.get("exists"):
                url = authorization.get("url")
                upload_key = authorization.get("uploadKey")
                content_type = authorization.get("contentType")
                prefix = authorization.get("prefix", "")
                suffix = authorization.get("suffix", "")
                if (
                    not isinstance(url, str)
                    or not isinstance(upload_key, str)
                    or not isinstance(content_type, str)
                    or not isinstance(prefix, str)
                    or not isinstance(suffix, str)
                    or not self._valid_upload_target(url, upload_key)
                ):
                    parsed_host = urlsplit(url).hostname if isinstance(url, str) else None
                    parsed_scheme = urlsplit(url).scheme if isinstance(url, str) else None
                    logger.warning(
                        "Rejected Zotero PDF upload target mode=%s scheme=%s host=%s",
                        self.mode,
                        parsed_scheme,
                        parsed_host,
                    )
                    raise ZoteroClientError("upstream_error", "Zotero 未提供有效的 PDF 上传地址")
                self._post_pdf_bytes(url, prefix.encode() + body + suffix.encode(), content_type)
                self._request("POST", path, headers=headers, data={"upload": upload_key})
        except ZoteroClientError as exc:
            if exc.code != "version_conflict" or not self.stored_pdf_matches(
                key, parent_item_key, checksum
            ):
                raise
        if not self.stored_pdf_matches(key, parent_item_key, checksum):
            raise ZoteroClientError("readback_mismatch", "回读了附件条目，PDF 文件暂未确认", True)

    def verify_readback(
        self, *, item_key: str, collection_key: str, note_key: str,
        recommendation_note_key: str | None = None,
    ) -> None:
        parent = self._read_item(item_key)
        if parent.get("deleted") or collection_key not in parent.get("collections", []):
            raise ZoteroClientError("readback_mismatch", "父条目回读缺少目标目录", True)
        keys = [note_key, recommendation_note_key] if recommendation_note_key else [note_key]
        if len(set(keys)) != len(keys):
            raise ZoteroClientError("readback_mismatch", "两份笔记返回了相同的回执", True)
        for key in keys:
            note = self._read_item(key)
            if (
                note.get("deleted") or note.get("itemType") != "note"
                or note.get("parentItem") != item_key
            ):
                raise ZoteroClientError("readback_mismatch", "子笔记回读未关联目标论文", True)
