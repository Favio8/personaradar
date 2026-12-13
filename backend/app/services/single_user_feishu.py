"""Optional Feishu delivery for papers already published to the local workspace."""

import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import urlparse
from uuid import NAMESPACE_URL, uuid5

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import MemberProfile, MemberRecommendation, Paper, PushLog
from app.services.cards import _feedback_button, escape_markdown, markdown_link
from app.services.direction_evidence import delivery_allowed
from app.services.feishu_service import FeishuApiError, FeishuService, FeishuTransportError
from app.services.safe_http import UnsafeUrlError, assert_public_http_url, assert_public_peer
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR


def build_webhook_signature(timestamp: int, secret: str) -> str:
    key = f"{timestamp}\n{secret}".encode()
    return base64.b64encode(hmac.digest(key, b"", "sha256")).decode("ascii")


def stable_delivery_id(job_id: str, channel: str, paper_id: int, target: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps([job_id, channel, paper_id, target])))


def build_decision_feishu_card(
    paper: Paper,
    recommendation: MemberRecommendation,
    decision_snapshot: dict[str, Any] | None,
    *,
    workbench_url: str,
    interactive: bool,
    delivery_id: str | None = None,
) -> dict[str, object]:
    snapshot = decision_snapshot or {}
    decision = snapshot.get("decision", {})
    title = "🔥 值得精读" if decision.get("tier") == "must_read" else "每日速览"
    lines = [
        markdown_link(paper.title, paper.url),
        "摘要：" + escape_markdown(decision.get("summary_zh") or recommendation.reason),
        "精读理由：" + escape_markdown(decision.get("must_read_reason") or recommendation.reason),
        "课题结合点：" + escape_markdown("；".join(decision.get("topic_fit", []))),
    ]
    for item in decision.get("evidence", []):
        location = " · ".join(str(item[k]) for k in ("source_id", "locator") if item.get(k))
        if item.get("page") is not None:
            location += f" · 第 {item['page']} 页"
        lines.append(escape_markdown(f"{location}：{item['observed']}"))
    models = " / ".join(
        str(snapshot[k]) for k in ("text_model", "vision_model", "critic_model") if snapshot.get(k)
    )
    verdict = "通过" if decision.get("critic_passed") else "未通过"
    lines.append(f"质检：{verdict} · 模型：{escape_markdown(models)}")
    if interactive:
        actions = []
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
            actions.append(button)
    else:
        actions = [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "打开工作台"},
                "url": workbench_url,
            }
        ]
    return {
        "header": {"title": {"tag": "plain_text", "content": title}},
        "elements": [
            {"tag": "markdown", "content": "\n".join(lines)},
            {"tag": "action", "actions": actions},
        ],
    }


def _validate_webhook_url(url: str, *, resolve: bool = True) -> str:
    checked = assert_public_http_url(url, resolve=resolve)
    if urlparse(checked).scheme != "https":
        raise UnsafeUrlError("Webhook URL must use https")
    return checked


def _post_webhook(settings: Settings, client: httpx.Client | None, card: dict[str, object]) -> None:
    url = _validate_webhook_url(settings.feishu_webhook_url, resolve=client is None)
    payload: dict[str, object] = {"msg_type": "interactive", "card": card}
    secret = settings.feishu_webhook_signing_secret.get_secret_value()
    if secret:
        timestamp = int(time.time())
        payload.update(timestamp=str(timestamp), sign=build_webhook_signature(timestamp, secret))
    if client is not None:
        response = client.post(url, json=payload, timeout=15, follow_redirects=False)
    else:
        with (
            httpx.Client(timeout=15, follow_redirects=False) as http,
            http.stream("POST", url, json=payload) as stream_resp,
        ):
            assert_public_peer(stream_resp)
            stream_resp.read()
            response = stream_resp
    if response.status_code != 200:
        raise FeishuApiError(f"Webhook HTTP {response.status_code}")
    try:
        receipt = response.json()
    except ValueError:
        raise FeishuTransportError("Invalid webhook receipt") from None
    code = receipt.get("code", receipt.get("StatusCode")) if isinstance(receipt, dict) else None
    if type(code) is not int or code != 0:
        raise FeishuApiError("Webhook rejected card")


def notify_single_user_scan_results(
    session: Session,
    settings: Settings,
    *,
    job_id: str,
    feishu_client: FeishuService | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    mode = settings.feishu_notification_mode
    stats = dict(sent=0, skipped=0, failed=0, unknown=0)
    if mode == "off":
        return {"mode": mode, **stats}
    target = (
        settings.feishu_webhook_url if mode == "webhook" else settings.feishu_recipient_open_id
    ).strip()
    if not target or (mode == "app" and target == LOCAL_SCHOLAR):
        field = "FEISHU_WEBHOOK_URL" if mode == "webhook" else "FEISHU_RECIPIENT_OPEN_ID"
        return {"mode": mode, **stats, "failed": 1, "error": f"Configure a valid {field}"}
    if mode == "webhook":
        try:
            target = _validate_webhook_url(target, resolve=http_client is None)
        except UnsafeUrlError:
            return {
                "mode": mode,
                **stats,
                "failed": 1,
                "error": "Configure a valid FEISHU_WEBHOOK_URL",
            }

    # Local publication already owns (job, LOCAL_CHAT, paper). Separate the external receipt.
    scope = f"feishu:{mode}:{hashlib.sha256(target.encode()).hexdigest()}"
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
            interactive=mode == "app",
            delivery_id=key,
        )
        if log is None:
            log = PushLog(job_id=job_id, chat_id=scope, paper_id=paper.id, channel=mode)
            session.add(log)
        # Persist the reconciliation ID before dispatch, including across process crashes.
        log.status, log.message_id, log.error = "unknown", key, "Awaiting Feishu receipt"
        session.commit()
        try:
            if mode == "app":
                feishu_client = feishu_client or FeishuService(settings)
                receipt = feishu_client.send_card_to_user(target, card, request_id=key)
                if not receipt:
                    raise FeishuTransportError("Missing message receipt")
                log.message_id = receipt
                log.pushed_to_open_ids = [target]
            else:
                _post_webhook(settings, http_client, card)
            log.status, log.error, log.pushed_at = "success", None, datetime.now(UTC)
            stats["sent"] += 1
        except (FeishuTransportError, httpx.TransportError) as exc:
            log.error = type(exc).__name__
            stats["unknown"] += 1
        except (FeishuApiError, UnsafeUrlError, httpx.HTTPError) as exc:
            log.status, log.error = "failed", type(exc).__name__
            stats["failed"] += 1
        session.commit()
    return {"mode": mode, **stats}
