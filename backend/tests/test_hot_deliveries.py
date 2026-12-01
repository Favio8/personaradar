from datetime import timedelta
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.security import AdminPrincipal, MemberPrincipal
from app.db.models import AdminAuditLog, FeishuChat, HotDelivery, MemberNewsFeedPref, NewsItem
from app.services.feishu_service import FeishuApiError, FeishuTransportError
from app.services.hot_deliveries import (
    create_hot_deliveries,
    deliver_hot_card,
    preview_hot_delivery,
)
from app.services.hot_projection import build_hot_ranking

pytestmark = pytest.mark.integration


def prepare(f: dict[str, Any], redis: Any) -> tuple[str, str]:
    with f["factory"]() as session:
        snapshot = build_hot_ranking(session, f["feeds"][:2], f["settings"], now=f["now"])
        session.commit()
        preview = preview_hot_delivery(
            session,
            MemberPrincipal(1, "student", "hot_self"),
            snapshot_id=snapshot.id,
            event_ids=[f["event_id"]],
            targets=[{"target_type": "user", "target_id": "hot_self"}],
            settings=f["settings"],
            redis=redis,
        )
        return preview["preview_token"], str(uuid4())


def test_preview_receipt_idempotency_and_mock_feishu(
    hot_fixture: dict[str, Any], aihot_redis: Any
) -> None:
    f = hot_fixture
    token, request_id = prepare(f, aihot_redis)
    with f["factory"]() as session:
        kwargs = dict(
            owner_key="member:hot_self",
            client_request_id=request_id,
            preview_token=token,
            settings=f["settings"],
            redis=aihot_redis,
        )
        rows = create_hot_deliveries(session, **kwargs)
        session.commit()
        assert create_hot_deliveries(session, **kwargs)[0].id == rows[0].id
        client = Mock()
        client.send_card_to_user.return_value = "mock-feishu-receipt"
        limiter = Mock()
        limiter.allow.return_value = (True, 0)
        assert (
            deliver_hot_card(session, rows[0].id, f["settings"], client=client, limiter=limiter)
            == "sent"
        )
        assert (
            deliver_hot_card(session, rows[0].id, f["settings"], client=client, limiter=limiter)
            == "sent"
        )
        assert client.send_card_to_user.call_count == 1
        assert client.send_card.call_count == 0
        assert client.send_card_to_user.call_args.kwargs["request_id"] == rows[0].id
        # Optional acceptance artifact contains only this synthetic fixture's exact sent card.
        import json
        import os
        from pathlib import Path

        if output := os.environ.get("AIHOT_ACCEPTANCE_OUTPUT"):
            folder = Path(output)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "mock-feishu-card.json").write_text(
                json.dumps(
                    {
                        "synthetic": True,
                        "receipt_status": rows[0].status,
                        "request_id": rows[0].id,
                        "http_calls": client.send_card_to_user.call_count,
                        "card": client.send_card_to_user.call_args.args[1],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        with pytest.raises(HTTPException, match="预览已用于发送"):
            create_hot_deliveries(session, **{**kwargs, "client_request_id": str(uuid4())})


def test_unknown_no_retry_and_correction_cancels(
    hot_fixture: dict[str, Any], aihot_redis: Any
) -> None:
    f = hot_fixture
    token, request_id = prepare(f, aihot_redis)
    with f["factory"]() as session:
        row = create_hot_deliveries(
            session,
            owner_key="member:hot_self",
            client_request_id=request_id,
            preview_token=token,
            settings=f["settings"],
            redis=aihot_redis,
        )[0]
        session.commit()
        client, limiter = Mock(), Mock()
        limiter.allow.return_value = (True, 0)
        client.send_card_to_user.side_effect = FeishuTransportError("response lost")
        assert (
            deliver_hot_card(session, row.id, f["settings"], client=client, limiter=limiter)
            == "unknown"
        )
        assert (
            deliver_hot_card(session, row.id, f["settings"], client=client, limiter=limiter)
            == "unknown"
        )
        assert client.send_card_to_user.call_count == 1
    token, request_id = prepare(f, aihot_redis)
    with f["factory"]() as session:
        row = create_hot_deliveries(
            session,
            owner_key="member:hot_self",
            client_request_id=request_id,
            preview_token=token,
            settings=f["settings"],
            redis=aihot_redis,
        )[0]
        session.commit()
        item = session.get(NewsItem, f["items"][0])
        item.content_hash = "changed"
        session.commit()
        assert (
            deliver_hot_card(session, row.id, f["settings"], client=Mock(), limiter=Mock())
            == "cancelled"
        )
        assert len(list(session.scalars(select(HotDelivery)))) == 2


def test_group_silence_defer_resume_and_retry_audit(hot_fixture, aihot_redis):
    f = hot_fixture
    with f["factory"]() as session:
        snapshot = build_hot_ranking(session, f["feeds"][:2], f["settings"], now=f["now"])
        session.commit()
        preview = preview_hot_delivery(
            session,
            AdminPrincipal(None, "teacher"),
            snapshot_id=snapshot.id,
            event_ids=[f["event_id"]],
            targets=[{"target_type": "chat", "target_id": "hot_chat"}],
            settings=f["settings"],
            redis=aihot_redis,
        )
        rows = create_hot_deliveries(
            session,
            owner_key="admin:teacher",
            client_request_id=str(uuid4()),
            preview_token=preview["preview_token"],
            settings=f["settings"],
            redis=aihot_redis,
        )
        session.commit()
        row = rows[0]
        chat = session.scalar(select(FeishuChat).where(FeishuChat.chat_id == "hot_chat"))
        chat.push_config = {"night_silence": {"enabled": True, "start": "00:00", "end": "23:59"}}
        session.commit()
        client = Mock()
        client.send_card.return_value = "synthetic-group-receipt"
        limiter = Mock()
        limiter.allow.return_value = (True, 0)
        night = f["now"].replace(hour=4, minute=0)
        assert (
            deliver_hot_card(
                session, row.id, f["settings"], now=night, client=client, limiter=limiter
            )
            == "deferred"
        )
        client.send_card.assert_not_called()
        chat.push_config = {"night_silence": {"enabled": False}}
        row.next_attempt_at = None
        session.commit()
        client.send_card.side_effect = FeishuApiError("synthetic rate limit", retryable=True)
        assert (
            deliver_hot_card(session, row.id, f["settings"], client=client, limiter=limiter)
            == "deferred"
        )
        row.next_attempt_at = None
        session.commit()
        client.send_card.side_effect = None
        assert (
            deliver_hot_card(session, row.id, f["settings"], client=client, limiter=limiter)
            == "sent"
        )
        assert all(call.kwargs["request_id"] == row.id for call in client.send_card.call_args_list)
        assert (
            len(
                list(
                    session.scalars(
                        select(AdminAuditLog).where(AdminAuditLog.resource_id == row.id)
                    )
                )
            )
            == 4
        )
        client.send_card_to_user.assert_not_called()


def test_subscription_change_invalidates_approved_preview(hot_fixture, aihot_redis):
    f = hot_fixture
    token, request_id = prepare(f, aihot_redis)
    with f["factory"]() as session:
        pref = session.scalar(
            select(MemberNewsFeedPref).where(MemberNewsFeedPref.feed_id == f["feeds"][1])
        )
        pref.enabled = False
        session.commit()
        with pytest.raises(HTTPException) as failure:
            create_hot_deliveries(
                session,
                owner_key="member:hot_self",
                client_request_id=request_id,
                preview_token=token,
                settings=f["settings"],
                redis=aihot_redis,
            )
        assert failure.value.status_code == 409


def test_reconcile_and_cleanup_preserve_inflight_and_unknown_receipts(
    hot_fixture, aihot_redis, monkeypatch
):
    from datetime import UTC, datetime

    from app.services.hot_projection import cleanup_history
    from app.workers import hot_tasks

    f = hot_fixture
    token, request_id = prepare(f, aihot_redis)
    with f["factory"]() as session:
        row = create_hot_deliveries(
            session,
            owner_key="member:hot_self",
            client_request_id=request_id,
            preview_token=token,
            settings=f["settings"],
            redis=aihot_redis,
        )[0]
        row.status = "sending"
        row.updated_at = datetime.now(UTC) - timedelta(minutes=5)
        row.created_at = datetime.now(UTC) - timedelta(days=91)
        session.commit()
        rid = row.id
        cleanup_history(session, datetime.now(UTC))
        session.commit()
        assert session.get(HotDelivery, rid).card_snapshot
    monkeypatch.setattr(hot_tasks, "SessionLocal", f["factory"])
    monkeypatch.setattr(hot_tasks, "get_settings", lambda: f["settings"])
    monkeypatch.setattr(hot_tasks.prepare_hot_observations, "delay", Mock())
    send = Mock()
    monkeypatch.setattr(hot_tasks.send_hot_delivery, "delay", send)
    assert hot_tasks.reconcile_hot_deliveries.run() >= 1
    send.assert_not_called()
    with f["factory"]() as session:
        assert session.get(HotDelivery, rid).status == "unknown"
        cleanup_history(session, datetime.now(UTC))
        session.commit()
        assert session.get(HotDelivery, rid) is not None
