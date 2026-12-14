import hashlib
import hmac
import json
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.routes import desktop_delivery as delivery_route
from app.api.security import MemberPrincipal, require_member
from app.core.config import Settings
from app.core.workspace_settings import write_workspace_preferences
from app.db.models import JobRun, JobStatus
from app.db.session import get_db
from app.schemas.llm import GoalPlan
from app.services import desktop_news, radar_scan
from app.services import single_user_feishu as feishu_notify
from app.services.daily_scan import DailyScanInput, save_preferences
from app.services.desktop_delivery import (
    SECTION,
    DeliveryPreferences,
    read_delivery,
    read_feishu_meta,
)
from app.services.feishu_service import FeishuService, FeishuTransportError
from app.services.single_user import LOCAL_CHAT, LOCAL_SCHOLAR


def _settings(tmp_path, mode="app", **kwargs) -> Settings:
    defaults = dict(
        _env_file=None,
        single_user_mode=True,
        desktop_managed=True,
        workspace_settings_dir=tmp_path,
        schedule_timezone="Asia/Shanghai",
        feishu_notification_mode=mode,
    )
    if mode == "app":
        defaults.setdefault("feishu_recipient_open_id", "ou_news_reader")
    elif mode == "webhook":
        defaults.setdefault("feishu_webhook_url", "https://robot.example.invalid/news")
    defaults.update(kwargs)
    return Settings(**defaults)


def _make_news_items(count: int, *, created_at: datetime | None = None) -> list[dict[str, object]]:
    ts = created_at.isoformat() if created_at is not None else None
    return [
        {
            "id": i,
            "identity": f"news-{i}",
            "title": f"Research Update #{i} [v2]",
            "source": "AI Daily [CN]",
            "url": f"https://news.example.com/articles/{i}",
            "already_alerted": False,
            "read": False,
            **({"created_at": ts} if ts is not None else {}),
        }
        for i in range(1, count + 1)
    ]


def test_news_digest_feishu_app_and_webhook_and_idempotency(tmp_path):
    items = _make_news_items(12)

    # 1. App mode
    app_settings = _settings(tmp_path, mode="app", feishu_recipient_open_id="ou_news_app_user")
    client = Mock(spec=FeishuService)
    client.send_card_to_user.return_value = "om_news_1"

    first = feishu_notify.notify_single_user_news_items(
        None,
        app_settings,
        dedupe_key="desktop-news:2026-12-02",
        kind="news",
        title="科研雷达 · 每日资讯汇总",
        subtitle="今日汇总 12 条订阅资讯",
        items=items,
        feishu_client=client,
    )
    second = feishu_notify.notify_single_user_news_items(
        None,
        app_settings,
        dedupe_key="desktop-news:2026-12-02",
        kind="news",
        title="科研雷达 · 每日资讯汇总",
        subtitle="今日汇总 12 条订阅资讯",
        items=items,
        feishu_client=client,
    )

    assert first["sent"] == 1 and second["skipped"] == 1
    assert client.send_card_to_user.call_count == 1
    target, card = client.send_card_to_user.call_args.args
    assert target == "ou_news_app_user"
    expected_req_id = feishu_notify.stable_news_request_id(
        "news", "desktop-news:2026-12-02", "ou_news_app_user"
    )
    assert client.send_card_to_user.call_args.kwargs == {"request_id": expected_req_id}
    assert card["config"] == {"wide_screen_mode": True}
    assert card["header"]["template"] == "turquoise"
    md = card["elements"][0]["content"]
    assert "10." in md and "11." not in md
    assert r"AI Daily \[CN\]" in md
    note_text = card["elements"][-1]["elements"][0]["content"]
    assert "另有 2 条资讯可在桌面工作台「资讯订阅」查看" in note_text

    meta = read_feishu_meta(app_settings)
    assert meta.last_delivery_kind == "news"
    assert meta.last_delivery_status == "success"
    assert meta.last_delivery_message_id == "om_news_1"

    # 2. Webhook mode with signature + idempotent rerun
    secret = "news-webhook-secret"
    wh_settings = _settings(
        tmp_path,
        mode="webhook",
        feishu_webhook_url="https://robot.example.invalid/news-hook",
        feishu_webhook_signing_secret=SecretStr(secret),
    )
    sent: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"code": 0})

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        r1 = feishu_notify.notify_single_user_news_items(
            None,
            wh_settings,
            dedupe_key="desktop-news:2026-12-02",
            kind="news",
            title="科研雷达 · 每日资讯汇总",
            subtitle="今日汇总 12 条订阅资讯",
            items=items,
            http_client=http,
        )
        r2 = feishu_notify.notify_single_user_news_items(
            None,
            wh_settings,
            dedupe_key="desktop-news:2026-12-02",
            kind="news",
            title="科研雷达 · 每日资讯汇总",
            subtitle="今日汇总 12 条订阅资讯",
            items=items,
            http_client=http,
        )

    assert r1["sent"] == 1 and r2["skipped"] == 1 and len(sent) == 1
    expected_sig = hmac.new(
        (str(sent[0]["timestamp"]) + "\n" + secret).encode(), b"", hashlib.sha256
    )
    assert sent[0]["sign"] == b64encode(expected_sig.digest()).decode()


def test_news_card_enforces_24kib_json_cap():
    huge_items = [
        {
            "id": i,
            "identity": f"huge-{i}",
            "title": "超长研究进展标题" * 20,
            "source": "来源期刊" * 10,
            "url": f"https://news.example.com/{'path/' * 60}{i}",
        }
        for i in range(1, 50)
    ]
    card = feishu_notify.build_desktop_news_feishu_card(
        huge_items,
        title="科研雷达 · 每日资讯汇总",
        subtitle="今日汇总 49 条订阅资讯",
        total_count=49,
        max_items=40,
    )
    encoded = json.dumps(card, ensure_ascii=False).encode("utf-8")
    assert len(encoded) <= 24 * 1024
    note = card["elements"][-1]["elements"][0]["content"]
    assert "另有" in note and "资讯订阅" in note


def test_news_dedupe_unknown_app_retries_with_same_request_id_while_webhook_stops(tmp_path):
    items = _make_news_items(2)

    app_settings = _settings(tmp_path, mode="app", feishu_recipient_open_id="ou_retry_news")
    client = Mock(spec=FeishuService)
    client.send_card_to_user.side_effect = [FeishuTransportError("timeout"), "om_news_recovered"]

    first = feishu_notify.notify_single_user_news_items(
        None,
        app_settings,
        dedupe_key="desktop-news:retry",
        kind="news",
        title="每日资讯",
        subtitle="2 条",
        items=items,
        feishu_client=client,
    )
    second = feishu_notify.notify_single_user_news_items(
        None,
        app_settings,
        dedupe_key="desktop-news:retry",
        kind="news",
        title="每日资讯",
        subtitle="2 条",
        items=items,
        feishu_client=client,
    )
    assert first["unknown"] == 1 and second["sent"] == 1
    assert (
        client.send_card_to_user.call_args_list[0].kwargs["request_id"]
        == client.send_card_to_user.call_args_list[1].kwargs["request_id"]
    )

    wh_settings = _settings(tmp_path, mode="webhook")
    calls = 0

    def timeout_first(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("lost", request=req)
        return httpx.Response(200, json={"code": 0})

    with httpx.Client(transport=httpx.MockTransport(timeout_first)) as http:
        w1 = feishu_notify.notify_single_user_news_items(
            None,
            wh_settings,
            dedupe_key="desktop-news:wh-retry",
            kind="news",
            title="每日资讯",
            subtitle="2 条",
            items=items,
            http_client=http,
        )
        w2 = feishu_notify.notify_single_user_news_items(
            None,
            wh_settings,
            dedupe_key="desktop-news:wh-retry",
            kind="news",
            title="每日资讯",
            subtitle="2 条",
            items=items,
            http_client=http,
        )
    assert w1["unknown"] == 1 and w2["unknown"] == 1 and calls == 1


def test_realtime_80_item_burst_aggregates_into_one_feishu_card(tmp_path, monkeypatch):
    now = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)
    settings = _settings(tmp_path, mode="app", feishu_recipient_open_id="ou_burst_user")
    prefs = DeliveryPreferences(
        realtime=True,
        realtime_since=now - timedelta(hours=1),
        news_desktop=True,
        realtime_feishu=True,
        feishu_realtime_since=now - timedelta(minutes=30),
    )
    items = _make_news_items(80, created_at=now - timedelta(minutes=5))
    db = Mock()
    notice = Mock()
    feishu_client = Mock(spec=FeishuService)
    feishu_client.send_card_to_user.return_value = "om_rt_batch"

    monkeypatch.setattr(desktop_news, "_eligible", lambda *_a, **_kw: (row for row in items))
    monkeypatch.setattr(desktop_news, "record_notice", notice)
    monkeypatch.setattr(feishu_notify, "FeishuService", lambda _s: feishu_client)

    desktop_news._realtime(db, settings, prefs, now)

    assert notice.call_count == 80
    # 80 items MUST aggregate into ONE single Feishu card with <= 8 items + overflow note!
    assert feishu_client.send_card_to_user.call_count == 1
    _target, card = feishu_client.send_card_to_user.call_args.args
    assert card["header"]["template"] == "blue"
    md = card["elements"][0]["content"]
    assert "8." in md and "9." not in md
    note_text = card["elements"][-1]["elements"][0]["content"]
    assert "另有 72 条资讯可在桌面工作台「资讯订阅」查看" in note_text

    # Rerunning with the same batch (even when news_desktop=False) does not resend!
    monkeypatch.setattr(desktop_news, "_eligible", lambda *_a, **_kw: (row for row in items))
    desktop_news._realtime(db, settings, prefs.model_copy(update={"news_desktop": False}), now)
    assert feishu_client.send_card_to_user.call_count == 1


def test_watermarks_suppress_earlier_daily_and_realtime_feishu_items(tmp_path, monkeypatch):
    # Daily slot: 2026-12-02 10:00 Asia/Shanghai == 2026-12-02 02:00 UTC.
    slot_utc = datetime(2026, 12, 2, 2, 0, tzinfo=UTC)
    now = slot_utc + timedelta(minutes=15)
    settings = _settings(tmp_path, mode="app", feishu_recipient_open_id="ou_watermark_user")
    items = _make_news_items(3, created_at=now - timedelta(minutes=5))

    # 1. Daily digest skipped for Feishu when feishu_news_since > slot, desktop still records.
    prefs_late = DeliveryPreferences(
        news_enabled=True,
        news_time="10:00",
        news_desktop=True,
        news_feishu=True,
        feishu_news_since=slot_utc + timedelta(minutes=5),
    )
    job = JobRun(status=JobStatus.PENDING, parameters={}, result={})
    feishu_mock = Mock()
    notice_mock = Mock()
    db = Mock()
    monkeypatch.setattr(desktop_news, "_job", lambda *_: None)
    monkeypatch.setattr(desktop_news, "create_job", lambda *_, **__: job)
    monkeypatch.setattr(desktop_news, "read_delivery", lambda _: prefs_late)
    monkeypatch.setattr(desktop_news, "_eligible", lambda *_: (row for row in items))
    monkeypatch.setattr(desktop_news, "record_notice", notice_mock)
    monkeypatch.setattr(desktop_news, "notify_single_user_news_items", feishu_mock)

    desktop_news._daily(db, settings, prefs_late, now, True)
    notice_mock.assert_called_once()
    feishu_mock.assert_not_called()

    # 2. Daily digest delivered to Feishu when feishu_news_since <= slot (and errors don't crash).
    prefs_ok = prefs_late.model_copy(update={"feishu_news_since": slot_utc - timedelta(minutes=5)})
    job2 = JobRun(status=JobStatus.PENDING, parameters={}, result={})
    feishu_mock.side_effect = RuntimeError("network down")
    monkeypatch.setattr(desktop_news, "create_job", lambda *_, **__: job2)
    monkeypatch.setattr(desktop_news, "read_delivery", lambda _: prefs_ok)
    monkeypatch.setattr(desktop_news, "_eligible", lambda *_: (row for row in items))

    desktop_news._daily(db, settings, prefs_ok, now, True)
    feishu_mock.assert_called_once()
    assert job2.result["desktop_stage"] == "delivered"

    # 3. Realtime watermark suppresses items created BEFORE feishu_realtime_since.
    watermark = now - timedelta(minutes=10)
    old_item = _make_news_items(1, created_at=watermark - timedelta(minutes=2))[0]
    old_item["identity"] = "old-1"
    new_item = _make_news_items(1, created_at=watermark + timedelta(minutes=2))[0]
    new_item["identity"] = "new-1"
    rt_prefs = DeliveryPreferences(
        realtime=True,
        realtime_since=watermark - timedelta(hours=1),
        realtime_feishu=True,
        feishu_realtime_since=watermark,
    )
    feishu_mock.reset_mock(side_effect=True)
    feishu_mock.return_value = {"mode": "app", "sent": 1, "skipped": 0, "failed": 0, "unknown": 0}
    monkeypatch.setattr(
        desktop_news, "_eligible", lambda *_a, **_kw: (row for row in [old_item, new_item])
    )
    desktop_news._realtime(db, settings, rt_prefs, now)
    feishu_mock.assert_called_once()
    sent_items = feishu_mock.call_args.kwargs["items"]
    assert [it["identity"] for it in sent_items] == ["new-1"]


def _run_scan_papers_fixture(
    tmp_path,
    monkeypatch,
    *,
    desktop_managed: bool,
    scheduled: bool,
    delivery_prefs: DeliveryPreferences,
    feishu_side_effect=None,
    feishu_return=None,
):
    now = datetime(2026, 12, 2, 1, 0, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)

    settings = _settings(
        tmp_path,
        mode="app",
        desktop_managed=desktop_managed,
        feishu_recipient_open_id="ou_scan_user",
    )
    write_workspace_preferences(settings, SECTION, delivery_prefs.model_dump(mode="json"))
    db = Mock()
    db.execute.return_value = []
    if scheduled:
        save_preferences(db, settings, DailyScanInput(enabled=True), now - timedelta(hours=2))
    monkeypatch.setattr(radar_scan, "datetime", Clock)
    monkeypatch.setattr(radar_scan, "get_redis", Mock())
    model = Mock(last_call_metadata={"model": "fixture"})
    model.plan_goal_search.return_value = GoalPlan(
        sources=["arxiv"],
        queries=["memory"],
        lookback_days=7,
        rationale="test",
    )
    monkeypatch.setattr(radar_scan, "LlmService", Mock(return_value=model))
    runner = Mock()
    runner.prepare.return_value = {"candidate_source": "goal_plan:arxiv", "candidates": 2}
    runner.push.return_value = {"push": {LOCAL_CHAT: {"count": 2}}}
    monkeypatch.setattr("app.services.pipeline.PipelineService", Mock(return_value=runner))
    monkeypatch.setattr(radar_scan, "_record_paper_delivery", Mock())
    monkeypatch.setattr(
        "app.services.zotero_export.enqueue_auto_must_read_exports", lambda *_a, **_kw: []
    )

    feishu_mock = Mock(
        return_value=feishu_return
        if feishu_return is not None
        else {"mode": "app", "sent": 2, "skipped": 0, "failed": 0, "unknown": 0},
        side_effect=feishu_side_effect,
    )
    monkeypatch.setattr(
        "app.services.single_user_feishu.notify_single_user_scan_results", feishu_mock
    )

    scan = JobRun(
        id="scan-1",
        kind="radar_scan",
        chat_id=LOCAL_CHAT,
        status=JobStatus.RUNNING,
        scheduled_for=now if scheduled else None,
        parameters={"profile_snapshot": {"input_version": "v1"}},
        result={},
    )
    job = JobRun(id="papers-job-1", parameters={}, result={})
    result = radar_scan._scan_papers(db, settings, job, scan=scan)
    return result, feishu_mock


def test_radar_scan_gates_paper_and_manual_feishu_and_decouples_failure(tmp_path, monkeypatch):
    # 1. desktop_managed + scheduled: paper_feishu=True sends; paper_feishu=False skips.
    res_on, mock_on = _run_scan_papers_fixture(
        tmp_path,
        monkeypatch,
        desktop_managed=True,
        scheduled=True,
        delivery_prefs=DeliveryPreferences(paper_feishu=True, manual_scan_feishu=False),
    )
    mock_on.assert_called_once()
    assert res_on["status"] == "completed" and res_on["feishu"]["sent"] == 2

    res_off, mock_off = _run_scan_papers_fixture(
        tmp_path,
        monkeypatch,
        desktop_managed=True,
        scheduled=True,
        delivery_prefs=DeliveryPreferences(paper_feishu=False, manual_scan_feishu=True),
    )
    mock_off.assert_not_called()
    assert "feishu" not in res_off

    # 2. desktop_managed + manual: default manual_scan_feishu=False skips; True sends.
    _, mock_manual_off = _run_scan_papers_fixture(
        tmp_path,
        monkeypatch,
        desktop_managed=True,
        scheduled=False,
        delivery_prefs=DeliveryPreferences(paper_feishu=True, manual_scan_feishu=False),
    )
    mock_manual_off.assert_not_called()

    _, mock_manual_on = _run_scan_papers_fixture(
        tmp_path,
        monkeypatch,
        desktop_managed=True,
        scheduled=False,
        delivery_prefs=DeliveryPreferences(paper_feishu=False, manual_scan_feishu=True),
    )
    mock_manual_on.assert_called_once()

    # 3. Non-desktop mode preserves existing behavior (pushes even on manual scan).
    _, mock_server = _run_scan_papers_fixture(
        tmp_path,
        monkeypatch,
        desktop_managed=False,
        scheduled=False,
        delivery_prefs=DeliveryPreferences(paper_feishu=False, manual_scan_feishu=False),
    )
    mock_server.assert_called_once()

    # 4. Feishu delivery failure does NOT mark paper discovery phase "partial".
    res_fail, _ = _run_scan_papers_fixture(
        tmp_path,
        monkeypatch,
        desktop_managed=True,
        scheduled=True,
        delivery_prefs=DeliveryPreferences(paper_feishu=True),
        feishu_return={
            "mode": "app",
            "sent": 0,
            "skipped": 0,
            "failed": 1,
            "unknown": 0,
            "error_code": "230002",
        },
    )
    assert res_fail["status"] == "completed"
    assert res_fail["published"] == 2
    assert res_fail["feishu"]["failed"] == 1
    assert "私聊" in res_fail["feishu"]["hint"]
    assert "飞书通知未全部送达" in (res_fail["retrieval_note"] or "")

    # 5. Unexpected Feishu exception also keeps status="completed".
    res_exc, _ = _run_scan_papers_fixture(
        tmp_path,
        monkeypatch,
        desktop_managed=True,
        scheduled=True,
        delivery_prefs=DeliveryPreferences(paper_feishu=True),
        feishu_side_effect=RuntimeError("unexpected crash"),
    )
    assert res_exc["status"] == "completed"
    assert res_exc["feishu"]["failed"] == 1
    assert res_exc["feishu"]["hint"]


def test_delivery_api_exposes_feishu_status_and_tracks_watermarks(tmp_path, monkeypatch):
    settings = _settings(tmp_path, mode="app", feishu_recipient_open_id="ou_api_user")
    db = Mock()
    db.execute.return_value.all.return_value = []
    db.scalars.return_value = []

    monkeypatch.setattr(delivery_route, "get_settings", lambda: settings)
    monkeypatch.setattr(delivery_route, "list_member_feed_options", lambda *_a: {"items": []})
    monkeypatch.setattr(delivery_route, "direction_contexts_for_open_id", lambda *_a: [])
    monkeypatch.setattr(delivery_route, "lock_workspace_scans", lambda _s: None)
    monkeypatch.setattr(delivery_route, "is_feishu_worker_online", lambda: True)
    monkeypatch.setattr(
        "app.services.desktop_news.news_schedule",
        lambda *_a: {"next_run_at": None, "status": "disabled"},
    )

    app = FastAPI()
    app.include_router(delivery_route.router)
    app.dependency_overrides[require_member] = lambda: MemberPrincipal(
        1, "local", LOCAL_SCHOLAR
    )
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)

    # Initial GET reflects connected Feishu state & online worker.
    initial = client.get("/api/member/radar/delivery")
    assert initial.status_code == 200
    body = initial.json()
    assert body["feishu_connected"] is True
    assert body["feishu_mode"] == "app"
    assert body["feishu_worker_online"] is True
    assert body["preferences"]["paper_feishu"] is True
    assert body["preferences"]["manual_scan_feishu"] is False
    assert body["preferences"]["news_feishu"] is True
    assert body["preferences"]["realtime_feishu"] is False
    assert body["preferences"]["feishu_news_since"] is None
    assert body["preferences"]["feishu_realtime_since"] is None

    # Turn news_feishu off first, then toggle both news_feishu & realtime_feishu False -> True.
    r_off = client.put(
        "/api/member/radar/delivery",
        json={"news_feishu": False, "realtime_feishu": False, "paper_feishu": True},
    )
    assert r_off.status_code == 200
    assert r_off.json()["preferences"]["feishu_news_since"] is None
    assert r_off.json()["preferences"]["feishu_realtime_since"] is None

    r_on = client.put(
        "/api/member/radar/delivery",
        json={
            "news_feishu": True,
            "realtime_feishu": True,
            "paper_feishu": True,
            "manual_scan_feishu": True,
        },
    )
    assert r_on.status_code == 200
    prefs_on = r_on.json()["preferences"]
    assert prefs_on["feishu_news_since"] is not None
    assert prefs_on["feishu_realtime_since"] is not None
    assert prefs_on["manual_scan_feishu"] is True
    first_news_since = prefs_on["feishu_news_since"]
    first_rt_since = prefs_on["feishu_realtime_since"]

    # Subsequent True -> True update MUST preserve watermarks.
    r_keep = client.put(
        "/api/member/radar/delivery",
        json={
            "news_feishu": True,
            "realtime_feishu": True,
            "paper_feishu": False,
            "manual_scan_feishu": False,
        },
    )
    assert r_keep.status_code == 200
    prefs_keep = r_keep.json()["preferences"]
    assert prefs_keep["feishu_news_since"] == first_news_since
    assert prefs_keep["feishu_realtime_since"] == first_rt_since
    assert read_delivery(settings).paper_feishu is False
