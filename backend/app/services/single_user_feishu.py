"""Optional Feishu delivery for papers and subscription news in the local workspace."""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlparse
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberProfile, MemberRecommendation, Paper, PushLog
from app.services.cards import _feedback_button, escape_markdown, markdown_link, truncate
from app.services.desktop_delivery import record_feishu_delivery_status
from app.services.direction_evidence import delivery_allowed
from app.services.feishu_service import (
    FeishuApiError,
    FeishuService,
    FeishuTransportError,
    is_feishu_worker_online,
)
from app.services.safe_http import (
    ClosedConnectionPeerError,
    UnsafeUrlError,
    assert_public_http_url,
    assert_public_peer,
    parse_ip_literal,
    safe_article_url,
)
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR

logger = logging.getLogger(__name__)

_RECIPIENT_OPEN_ID_RE = re.compile(r"^ou_[A-Za-z0-9_-]{1,125}$")
_SAFE_ERROR_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_OFFICIAL_WEBHOOK_HOSTS = frozenset({"open.feishu.cn", "open.larksuite.com"})
_OFFICIAL_WEBHOOK_PATH_PREFIX = "/open-apis/bot/v2/hook/"
_MAX_WEBHOOK_RESPONSE_BYTES = 64 * 1024
_MAX_NEWS_CARD_BYTES = 24 * 1024
_DELIVERY_PACING_SECONDS = 0.25
_NEWS_RECEIPTS_FILENAME = "feishu_news_receipts.json"
_MAX_NEWS_RECEIPTS = 500
_MAX_REALTIME_IDENTITIES = 1000
_RECEIPTS_THREAD_LOCK = threading.Lock()
_RECEIPT_LOCK_TIMEOUT_SECONDS = 10.0


def build_webhook_signature(timestamp: int, secret: str) -> str:
    key = f"{timestamp}\n{secret}".encode()
    return base64.b64encode(hmac.digest(key, b"", "sha256")).decode("ascii")


def stable_delivery_id(job_id: str, channel: str, paper_id: int, target: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps([job_id, channel, paper_id, target])))


def stable_news_request_id(kind: str, dedupe_key: str, target: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps(["feishu-news", kind, dedupe_key, target])))


def _is_valid_recipient_open_id(value: str) -> bool:
    return bool(value and value != LOCAL_SCHOLAR and _RECIPIENT_OPEN_ID_RE.fullmatch(value))


def _safe_error_code(exc: Exception) -> str:
    code = getattr(exc, "error_code", None)
    if isinstance(code, str) and _SAFE_ERROR_CODE_RE.fullmatch(code):
        return code
    return ""


def _format_log_error(exc: Exception) -> str:
    if isinstance(exc, FeishuApiError) and not isinstance(exc, FeishuTransportError):
        code = _safe_error_code(exc)
        if code:
            return f"{type(exc).__name__}:{code}"
    return type(exc).__name__


def _is_loopback_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").strip().strip("[]").rstrip(".").casefold()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost"):
        return True
    literal = parse_ip_literal(host)
    return literal is not None and (literal.is_loopback or literal.is_unspecified)


def _safe_workbench_url(url: str, *, allow_loopback: bool) -> str | None:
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
    if not parsed.hostname:
        return None
    if _is_loopback_url(raw):
        if allow_loopback:
            return raw.replace("(", "%28").replace(")", "%29")
        return None
    return safe_article_url(raw)


def build_decision_feishu_card(
    paper: Paper,
    recommendation: MemberRecommendation,
    decision_snapshot: dict[str, Any] | None,
    *,
    workbench_url: str,
    interactive: bool,
    delivery_id: str | None = None,
    desktop_managed: bool = False,
) -> dict[str, object]:
    snapshot = decision_snapshot if isinstance(decision_snapshot, dict) else {}
    raw_decision = snapshot.get("decision")
    decision = raw_decision if isinstance(raw_decision, dict) else {}
    must_read = decision.get("tier") == "must_read"
    title = "🔥 值得精读" if must_read else "每日速览"
    raw_topic_fit = decision.get("topic_fit") or []
    topic_fit = (
        [str(item) for item in raw_topic_fit if item is not None and str(item).strip()]
        if isinstance(raw_topic_fit, (list, tuple))
        else []
    )
    lines = [
        markdown_link(paper.title, paper.url),
        "摘要：" + escape_markdown(str(decision.get("summary_zh") or recommendation.reason or "")),
        "精读理由："
        + escape_markdown(str(decision.get("must_read_reason") or recommendation.reason or "")),
        "课题结合点：" + escape_markdown("；".join(topic_fit)),
    ]
    raw_evidence = decision.get("evidence") or []
    if isinstance(raw_evidence, list):
        for item in raw_evidence:
            if not isinstance(item, dict):
                continue
            observed = item.get("observed")
            if observed is None or not str(observed).strip():
                continue
            location = " · ".join(str(item[k]) for k in ("source_id", "locator") if item.get(k))
            if item.get("page") is not None:
                location = (
                    f"{location} · 第 {item['page']} 页" if location else f"第 {item['page']} 页"
                )
            prefix = f"{location}：" if location else ""
            lines.append(escape_markdown(f"{prefix}{observed}"))
    models = " / ".join(
        str(snapshot[k]) for k in ("text_model", "vision_model", "critic_model") if snapshot.get(k)
    )
    verdict = "通过" if decision.get("critic_passed") else "未通过"
    lines.append(f"质检：{verdict} · 模型：{escape_markdown(models)}")

    safe_paper = safe_article_url(paper.url)
    elements: list[dict[str, object]] = [{"tag": "markdown", "content": "\n".join(lines)}]
    if interactive:
        if safe_paper:
            elements.append(
                {
                    "tag": "action",
                    "actions": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "查看原文"},
                            "url": safe_paper,
                        }
                    ],
                }
            )
        feedback_actions: list[dict[str, object]] = []
        for label, kind in [
            ("感兴趣", "interested"),
            ("不相关", "not_relevant"),
            ("稍后阅读", "read_later"),
        ]:
            button = _feedback_button(label, kind, paper.id)
            cast(dict[str, object], button["value"]).update(
                delivery_id=delivery_id
                or stable_delivery_id(recommendation.job_id or "", "app", paper.id, LOCAL_SCHOLAR),
                job_id=recommendation.job_id,
            )
            feedback_actions.append(button)
        elements.append({"tag": "action", "actions": feedback_actions})
    else:
        safe_wb = _safe_workbench_url(workbench_url, allow_loopback=not desktop_managed)
        actions: list[dict[str, object]] = []
        if safe_wb:
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "打开工作台"},
                    "url": safe_wb,
                }
            )
            if desktop_managed and safe_paper:
                actions.append(
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "查看原文"},
                        "url": safe_paper,
                    }
                )
        elif safe_paper:
            actions.append(
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": "查看原文"},
                    "url": safe_paper,
                }
            )
        if actions:
            elements.append({"tag": "action", "actions": actions})
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "orange" if must_read else "turquoise",
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": elements,
    }


def _validate_webhook_url(
    url: str,
    *,
    resolve: bool = True,
    require_official_host: bool | None = None,
    proxy_url: str | None = None,
    trust_env: bool = True,
) -> str:
    checked = assert_public_http_url(url, resolve=False)
    parsed = urlparse(checked)
    if parsed.scheme != "https":
        raise UnsafeUrlError("Webhook URL must use https")
    enforce_official = resolve if require_official_host is None else require_official_host
    if enforce_official:
        host = (parsed.hostname or "").rstrip(".").casefold()
        if host not in _OFFICIAL_WEBHOOK_HOSTS:
            raise UnsafeUrlError("Webhook URL must target official Feishu or Lark host")
        if parsed.port not in (None, 443):
            raise UnsafeUrlError("Webhook URL must use standard HTTPS port")
        if not parsed.path.startswith(_OFFICIAL_WEBHOOK_PATH_PREFIX):
            raise UnsafeUrlError("Webhook URL must use official Feishu bot hook path")
        token = parsed.path.removeprefix(_OFFICIAL_WEBHOOK_PATH_PREFIX)
        if not token or "/" in token or token in {".", ".."}:
            raise UnsafeUrlError("Webhook URL is missing a valid hook token")
    if resolve:
        assert_public_http_url(checked, resolve=True, proxy_url=proxy_url, trust_env=trust_env)
    return checked


def _read_bounded_response_bytes(
    response: httpx.Response, *, max_bytes: int = _MAX_WEBHOOK_RESPONSE_BYTES
) -> bytes:
    length = response.headers.get("content-length")
    if length and length.isdigit() and int(length) > max_bytes:
        raise FeishuTransportError("Webhook response exceeded size limit", retryable=False)
    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise FeishuTransportError("Webhook response exceeded size limit", retryable=False)
        chunks.append(chunk)
    return b"".join(chunks)


def _post_webhook(settings: Settings, client: httpx.Client | None, card: dict[str, object]) -> None:
    proxy = (settings.topic_search_proxy or "").strip() or None
    trust_env = proxy is None
    url = _validate_webhook_url(
        settings.feishu_webhook_url,
        resolve=client is None,
        proxy_url=proxy,
        trust_env=trust_env,
    )
    payload: dict[str, object] = {"msg_type": "interactive", "card": card}
    secret = settings.feishu_webhook_signing_secret.get_secret_value()
    if secret:
        timestamp = int(time.time())
        payload.update(timestamp=str(timestamp), sign=build_webhook_signature(timestamp, secret))
    if client is not None:
        with client.stream(
            "POST", url, json=payload, timeout=15, follow_redirects=False
        ) as stream_resp:
            status_code = stream_resp.status_code
            if status_code != 200:
                raise FeishuApiError(
                    f"Webhook HTTP {status_code}", error_code=f"http_{status_code}"
                )
            body = _read_bounded_response_bytes(stream_resp)
    else:
        with (
            httpx.Client(
                proxy=proxy,
                trust_env=trust_env,
                timeout=15,
                follow_redirects=False,
            ) as http,
            http.stream("POST", url, json=payload) as stream_resp,
        ):
            assert_public_peer(stream_resp, proxy_url=proxy, trust_env=trust_env)
            status_code = stream_resp.status_code
            if status_code != 200:
                raise FeishuApiError(
                    f"Webhook HTTP {status_code}", error_code=f"http_{status_code}"
                )
            body = _read_bounded_response_bytes(stream_resp)
    try:
        receipt = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise FeishuTransportError("Invalid webhook receipt") from None
    code = receipt.get("code", receipt.get("StatusCode")) if isinstance(receipt, dict) else None
    if type(code) is not int or code != 0:
        code_str = str(code) if isinstance(code, (int, str)) and str(code).strip() else None
        raise FeishuApiError("Webhook rejected card", error_code=code_str)


def _validate_target(
    settings: Settings, *, resolve_webhook: bool
) -> tuple[str | None, str | None]:
    mode = settings.feishu_notification_mode
    target = (
        settings.feishu_webhook_url if mode == "webhook" else settings.feishu_recipient_open_id
    ).strip()
    if mode == "app":
        if not _is_valid_recipient_open_id(target):
            return None, "Configure a valid FEISHU_RECIPIENT_OPEN_ID"
        return target, None
    if not target:
        return None, "Configure a valid FEISHU_WEBHOOK_URL"
    proxy = (settings.topic_search_proxy or "").strip() or None
    try:
        validated = _validate_webhook_url(
            target,
            resolve=resolve_webhook,
            proxy_url=proxy,
            trust_env=proxy is None,
        )
    except UnsafeUrlError:
        return None, "Configure a valid FEISHU_WEBHOOK_URL"
    return validated, None


def _target_scope(mode: str, target: str) -> str:
    return f"feishu:{mode}:{hashlib.sha256(target.encode()).hexdigest()}"


def _delivery_summary_status(stats: dict[str, int]) -> str:
    if stats["sent"] > 0 and stats["failed"] == 0 and stats["unknown"] == 0:
        return "success"
    if stats["sent"] > 0:
        return "partial"
    if stats["failed"] > 0:
        return "failed"
    return "unknown"


def notify_single_user_scan_results(
    session: Session,
    settings: Settings,
    *,
    job_id: str,
    feishu_client: FeishuService | None = None,
    http_client: httpx.Client | None = None,
    interactive_enabled: bool | None = None,
) -> dict[str, Any]:
    mode = settings.feishu_notification_mode
    stats = dict(sent=0, skipped=0, failed=0, unknown=0)
    if mode == "off":
        return {"mode": mode, **stats}
    target, config_error = _validate_target(settings, resolve_webhook=http_client is None)
    if config_error or target is None:
        record_feishu_delivery_status(
            settings, kind="papers", status="failed", error_code="invalid_config"
        )
        return {"mode": mode, **stats, "failed": 1, "error": config_error}

    if mode == "app":
        if interactive_enabled is not None:
            use_interactive = bool(interactive_enabled)
        elif settings.desktop_managed:
            use_interactive = is_feishu_worker_online()
        else:
            use_interactive = True
    else:
        use_interactive = False

    # Local publication already owns (job, LOCAL_CHAT, paper). Separate the external receipt.
    scope = _target_scope(mode, target)
    rows = (
        select(MemberRecommendation, Paper, MemberProfile)
        .join(Paper, Paper.id == MemberRecommendation.paper_id)
        .join(MemberProfile, MemberProfile.id == MemberRecommendation.member_profile_id)
        .where(
            MemberRecommendation.chat_id == LOCAL_CHAT,
            MemberRecommendation.job_id == job_id,
            MemberRecommendation.status == "pushed",
            MemberProfile.open_id == LOCAL_SCHOLAR,
        )
    )
    ids = session.scalars(
        rows.with_only_columns(MemberRecommendation.id).order_by(MemberRecommendation.id)
    ).all()
    dispatched = 0
    last_error_code = ""
    last_message_id = ""
    for rec_id in ids:
        row = session.execute(
            rows.where(MemberRecommendation.id == rec_id)
            .with_for_update(of=MemberRecommendation)
            .execution_options(populate_existing=True)
        ).one_or_none()
        if row is None:
            stats["skipped"] += 1
            continue
        rec, paper, profile = row
        log = session.scalar(
            select(PushLog).where(
                PushLog.job_id == job_id, PushLog.chat_id == scope, PushLog.paper_id == paper.id
            )
        )
        if log and log.status == "success":
            stats["skipped"] += 1
            continue
        if log and log.status == "unknown" and mode != "app":
            stats["unknown"] += 1
            continue
        snapshot = (rec.combined_evidence or {}).get("decision_snapshot")
        if not isinstance(snapshot, dict) or not delivery_allowed(
            session,
            settings,
            profile,
            paper,
            rec.direction_evidence,
            combined_evidence=rec.combined_evidence,
            chat_id=LOCAL_CHAT,
        ):
            stats["skipped"] += 1
            continue
        key = (
            log.message_id
            if (mode == "app" and log is not None and log.status == "unknown" and log.message_id)
            else stable_delivery_id(job_id, mode, paper.id, target)
        )
        card = build_decision_feishu_card(
            paper,
            rec,
            snapshot,
            workbench_url=settings.admin_frontend_url,
            interactive=use_interactive,
            delivery_id=key,
            desktop_managed=settings.desktop_managed,
        )
        if log is None:
            log = PushLog(job_id=job_id, chat_id=scope, paper_id=paper.id, channel=mode)
            session.add(log)
        # Persist the reconciliation ID before dispatch, including across process crashes.
        log.status, log.message_id, log.error = "unknown", key, "Awaiting Feishu receipt"
        session.commit()
        if dispatched > 0 and http_client is None and feishu_client is None:
            time.sleep(_DELIVERY_PACING_SECONDS)
        dispatched += 1
        try:
            if mode == "app":
                feishu_client = feishu_client or FeishuService(settings)
                receipt = feishu_client.send_card_to_user(target, card, request_id=key)
                if not receipt:
                    raise FeishuTransportError("Missing message receipt")
                log.message_id = receipt
                log.pushed_to_open_ids = [target]
                last_message_id = receipt
            else:
                _post_webhook(settings, http_client, card)
                last_message_id = key
            log.status, log.error, log.pushed_at = "success", None, datetime.now(UTC)
            stats["sent"] += 1
        except (FeishuTransportError, ClosedConnectionPeerError, httpx.TransportError) as exc:
            log.error = _format_log_error(exc)
            last_error_code = _safe_error_code(exc) or type(exc).__name__
            stats["unknown"] += 1
        except (FeishuApiError, UnsafeUrlError, httpx.HTTPError) as exc:
            log.status, log.error = "failed", _format_log_error(exc)
            last_error_code = _safe_error_code(exc) or type(exc).__name__
            stats["failed"] += 1
        session.commit()

    if stats["sent"] + stats["failed"] + stats["unknown"] > 0:
        record_feishu_delivery_status(
            settings,
            kind="papers",
            status=_delivery_summary_status(stats),
            error_code=last_error_code if (stats["failed"] or stats["unknown"]) else "",
            message_id=last_message_id,
        )
    return {
        "mode": mode,
        **stats,
        **({"error_code": last_error_code} if last_error_code else {}),
    }


def _format_news_card_line(
    index: int, item: dict[str, object], *, title_limit: int = 140, include_url: bool = True
) -> str:
    raw_title = str(item.get("title") or "").strip() or "未命名资讯"
    raw_url = str(item.get("url") or "").strip() if include_url else ""
    raw_source = str(item.get("source") or "").strip()
    headline = (
        markdown_link(raw_title, raw_url, title_limit=title_limit)
        if raw_url
        else escape_markdown(truncate(raw_title, title_limit))
    )
    if raw_source:
        return f"{index}. {headline} · {escape_markdown(truncate(raw_source, 40))}"
    return f"{index}. {headline}"


def build_desktop_news_feishu_card(
    items: list[dict[str, object]],
    *,
    title: str,
    subtitle: str,
    total_count: int,
    max_items: int = 10,
    template: str = "turquoise",
) -> dict[str, object]:
    effective_total = max(total_count, len(items))
    clean_title = truncate(title.strip() or "科研雷达 · 资讯推送", 100)
    clean_subtitle = truncate(subtitle.strip(), 160)

    def _assemble(
        shown_count: int, *, title_limit: int = 140, include_url: bool = True
    ) -> dict[str, object]:
        shown = items[:shown_count]
        lines: list[str] = []
        if clean_subtitle:
            lines.append(f"**{escape_markdown(clean_subtitle)}**")
        for idx, item in enumerate(shown, start=1):
            lines.append(
                _format_news_card_line(idx, item, title_limit=title_limit, include_url=include_url)
            )
        overflow = max(0, effective_total - len(shown))
        note_text = (
            f"另有 {overflow} 条资讯可在桌面工作台「资讯订阅」查看"
            if overflow > 0
            else "可在桌面工作台「资讯订阅」查看完整内容与 AI 摘要"
        )
        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": template,
                "title": {"tag": "plain_text", "content": clean_title},
            },
            "elements": [
                {"tag": "markdown", "content": "\n".join(lines)},
                {"tag": "note", "elements": [{"tag": "plain_text", "content": note_text}]},
            ],
        }

    def _serialized_size(card: dict[str, object]) -> int:
        return len(json.dumps(card, ensure_ascii=False).encode("utf-8"))

    shown_count = min(len(items), max(0, max_items))
    card = _assemble(shown_count)
    while shown_count > 1 and _serialized_size(card) > _MAX_NEWS_CARD_BYTES:
        shown_count -= 1
        card = _assemble(shown_count)
    if _serialized_size(card) > _MAX_NEWS_CARD_BYTES:
        card = _assemble(shown_count, title_limit=80, include_url=False)
    return card


@contextmanager
def _news_receipts_file_lock(directory: Path) -> Iterator[None]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = directory / ".feishu_news_receipts.lock"
    with _RECEIPTS_THREAD_LOCK, open(lock_path, "a+b") as lock_file:
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        if sys.platform == "win32":
            import msvcrt

            deadline = time.monotonic() + _RECEIPT_LOCK_TIMEOUT_SECONDS
            locked = False
            while True:
                lock_file.seek(0)
                try:
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            try:
                yield
            finally:
                if locked:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _read_news_receipts_unlocked(path: Path) -> dict[str, Any]:
    empty: dict[str, Any] = {"version": 1, "entries": {}, "realtime_identities": {}}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty
    except (OSError, UnicodeError, ValueError):
        logger.warning("Feishu news receipt cache could not be read; starting clean")
        return empty
    if not isinstance(parsed, dict):
        return empty
    entries = parsed.get("entries")
    rt_ids = parsed.get("realtime_identities")
    return {
        "version": 1,
        "entries": dict(entries) if isinstance(entries, dict) else {},
        "realtime_identities": dict(rt_ids) if isinstance(rt_ids, dict) else {},
    }


def _write_news_receipts_unlocked(directory: Path, path: Path, payload: dict[str, Any]) -> None:
    entries = payload.get("entries", {})
    if len(entries) > _MAX_NEWS_RECEIPTS:
        trimmed = list(entries.items())[-_MAX_NEWS_RECEIPTS:]
        payload["entries"] = dict(trimmed)
    rt_ids = payload.get("realtime_identities", {})
    if len(rt_ids) > _MAX_REALTIME_IDENTITIES:
        trimmed_rt = list(rt_ids.items())[-_MAX_REALTIME_IDENTITIES:]
        payload["realtime_identities"] = dict(trimmed_rt)
    fd, filename = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(8):
            try:
                os.replace(filename, path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        Path(filename).unlink(missing_ok=True)


def filter_unsent_realtime_feishu_items(
    settings: Settings, items: list[dict[str, object]]
) -> list[dict[str, object]]:
    """Return realtime items not yet sent or in-flight for the current Feishu target."""
    if settings.feishu_notification_mode == "off" or not items:
        return []
    target, err = _validate_target(settings, resolve_webhook=False)
    if err or target is None:
        return list(items)
    scope = _target_scope(settings.feishu_notification_mode, target)
    path = settings.workspace_settings_dir / _NEWS_RECEIPTS_FILENAME
    try:
        with _news_receipts_file_lock(settings.workspace_settings_dir):
            data = _read_news_receipts_unlocked(path)
    except OSError:
        return list(items)
    sent_map = data.get("realtime_identities", {})
    unsent: list[dict[str, object]] = []
    for item in items:
        ident = str(item.get("identity") or item.get("id") or "")
        if ident and f"{scope}:{ident}" in sent_map:
            continue
        unsent.append(item)
    return unsent


def notify_single_user_news_items(
    session: Session | None,
    settings: Settings,
    *,
    dedupe_key: str,
    kind: Literal["news", "realtime"],
    title: str,
    subtitle: str,
    items: list[dict[str, object]],
    feishu_client: FeishuService | None = None,
    http_client: httpx.Client | None = None,
    max_items: int | None = None,
    total_count: int | None = None,
) -> dict[str, Any]:
    del session  # Kept for signature alignment with paper delivery helpers.
    mode = settings.feishu_notification_mode
    stats = dict(sent=0, skipped=0, failed=0, unknown=0)
    if mode == "off" or not items:
        return {"mode": mode, **stats}
    target, config_error = _validate_target(settings, resolve_webhook=http_client is None)
    if config_error or target is None:
        record_feishu_delivery_status(
            settings, kind=kind, status="failed", error_code="invalid_config"
        )
        return {"mode": mode, **stats, "failed": 1, "error": config_error}

    scope = _target_scope(mode, target)
    receipt_key = f"{scope}:{kind}:{dedupe_key}"
    receipts_dir = settings.workspace_settings_dir
    receipts_path = receipts_dir / _NEWS_RECEIPTS_FILENAME
    request_id = stable_news_request_id(kind, dedupe_key, target)

    with _news_receipts_file_lock(receipts_dir):
        data = _read_news_receipts_unlocked(receipts_path)
        existing = data["entries"].get(receipt_key)
        if isinstance(existing, dict):
            existing_status = existing.get("status")
            if existing_status == "success":
                stats["skipped"] = 1
                return {"mode": mode, **stats}
            if existing_status == "unknown" and mode != "app":
                stats["unknown"] = 1
                return {"mode": mode, **stats}
            if existing_status == "unknown" and mode == "app" and existing.get("request_id"):
                request_id = str(existing["request_id"])
        data["entries"].pop(receipt_key, None)
        data["entries"][receipt_key] = {
            "status": "unknown",
            "request_id": request_id,
            "message_id": "",
            "updated_at": datetime.now(UTC).isoformat(),
        }
        _write_news_receipts_unlocked(receipts_dir, receipts_path, data)

    effective_max = (8 if kind == "realtime" else 10) if max_items is None else max_items
    effective_total = len(items) if total_count is None else total_count
    card = build_desktop_news_feishu_card(
        items,
        title=title,
        subtitle=subtitle,
        total_count=effective_total,
        max_items=effective_max,
        template="blue" if kind == "realtime" else "turquoise",
    )

    final_status = "unknown"
    error_code = ""
    message_id = ""
    try:
        if mode == "app":
            client = feishu_client or FeishuService(settings)
            receipt = client.send_card_to_user(target, card, request_id=request_id)
            if not receipt:
                raise FeishuTransportError("Missing message receipt")
            message_id = receipt
        else:
            _post_webhook(settings, http_client, card)
            message_id = request_id
        final_status = "success"
        stats["sent"] = 1
    except (FeishuTransportError, ClosedConnectionPeerError, httpx.TransportError) as exc:
        final_status = "unknown"
        error_code = _safe_error_code(exc) or type(exc).__name__
        stats["unknown"] = 1
    except (FeishuApiError, UnsafeUrlError, httpx.HTTPError) as exc:
        final_status = "failed"
        error_code = _safe_error_code(exc) or type(exc).__name__
        stats["failed"] = 1

    now_iso = datetime.now(UTC).isoformat()
    with _news_receipts_file_lock(receipts_dir):
        data = _read_news_receipts_unlocked(receipts_path)
        data["entries"].pop(receipt_key, None)
        data["entries"][receipt_key] = {
            "status": final_status,
            "request_id": request_id,
            "message_id": message_id,
            "updated_at": now_iso,
        }
        if kind == "realtime" and (
            final_status == "success" or (final_status == "unknown" and mode != "app")
        ):
            for item in items:
                ident = str(item.get("identity") or item.get("id") or "")
                if ident:
                    rt_key = f"{scope}:{ident}"
                    data["realtime_identities"].pop(rt_key, None)
                    data["realtime_identities"][rt_key] = now_iso
        _write_news_receipts_unlocked(receipts_dir, receipts_path, data)

    record_feishu_delivery_status(
        settings,
        kind=kind,
        status=final_status,
        error_code=error_code,
        message_id=message_id,
    )
    return {
        "mode": mode,
        **stats,
        **({"error_code": error_code} if error_code else {}),
    }
