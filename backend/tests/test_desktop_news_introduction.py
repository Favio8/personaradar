from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import desktop_delivery
from app.api.security import MemberPrincipal, require_member
from app.core.config import Settings
from app.db.models import NewsItem
from app.db.session import get_db
from app.services import desktop_reading
from app.services.single_user import LOCAL_SCHOLAR

ENDPOINT = "/api/member/radar/delivery/news/7/introduction"
ORIGINAL = "https://publisher.example/post"


@pytest.fixture
def introduction_client(monkeypatch):
    settings = Settings(_env_file=None, single_user_mode=True)
    story = NewsItem(id=7, summary="", url="https://feed.example/item", original_url=ORIGINAL)
    site = Mock()
    monkeypatch.setattr(desktop_delivery, "get_settings", lambda: settings)
    monkeypatch.setattr(desktop_delivery, "_news_row", lambda *_: (story, None, None))
    monkeypatch.setattr(desktop_reading, "fetch_public_http", site)
    app = FastAPI()
    app.include_router(desktop_delivery.router)
    app.dependency_overrides[get_db] = lambda: Mock()
    app.dependency_overrides[require_member] = lambda: MemberPrincipal(1, "user", LOCAL_SCHOLAR)
    with TestClient(app) as client:
        yield client, story, site


@pytest.mark.parametrize(
    ("content_type", "html", "expected"),
    [
        ("text/html; charset=utf-8", '<meta property="og:description" content="R&amp;D news">',
         "R&D news"),
        ("text/html", "<title>A title alone</title>", None),
        ("application/pdf", '<meta name="description" content="Not an HTML page">', None),
    ],
)
def test_reads_publisher_introduction(introduction_client, content_type, html, expected):
    client, _, site = introduction_client
    site.return_value = httpx.Response(200, headers={"Content-Type": content_type}, text=html)

    response = client.post(ENDPOINT)

    assert response.status_code == 200
    assert response.json() == {"introduction": expected}
    assert site.call_args.args == (ORIGINAL,)
    assert site.call_args.kwargs["validate_url"] is desktop_reading.assert_public_http_shape


def test_existing_summary_needs_no_fetch(introduction_client):
    client, story, site = introduction_client
    story.summary = "Already provided by RSS."
    assert client.post(ENDPOINT).json() == {"introduction": None}
    site.assert_not_called()


def test_fetch_failure_leaves_original_link_available(introduction_client):
    client, _, site = introduction_client
    site.side_effect = httpx.ReadTimeout("publisher did not respond")
    response = client.post(ENDPOINT)
    assert response.status_code == 502
    assert "打开原文" in response.json()["detail"]


def test_refresh_news_threads_force_flag_to_ingest(monkeypatch):
    from app.services import desktop_news

    captured: dict[str, object] = {}

    class _Lock:
        def acquire(self, blocking: bool = False) -> bool:
            return True

        def owned(self) -> bool:
            return True

        def release(self) -> None:
            return None

    class _Redis:
        def lock(self, *_args: object, **_kwargs: object) -> _Lock:
            return _Lock()

    class _Pipeline:
        def __init__(self, _session: object, *, settings: Settings) -> None:
            self._settings = settings

        def ingest(
            self,
            *,
            open_id: str | None = None,
            desktop_delivery: bool = False,
            force: bool = False,
        ) -> dict[str, object]:
            captured.update(open_id=open_id, desktop_delivery=desktop_delivery, force=force)
            return {"feeds": 1, "failed": []}

    monkeypatch.setattr(desktop_news, "get_redis", lambda: _Redis())
    monkeypatch.setattr(desktop_news, "NewsPipelineService", _Pipeline)
    monkeypatch.setattr(desktop_news, "read_delivery", lambda _s: Mock())
    monkeypatch.setattr(desktop_news, "_realtime", lambda *_a: None)
    monkeypatch.setattr(desktop_news, "_daily", lambda *_a: None)

    settings = Settings(_env_file=None, desktop_managed=True, single_user_mode=True)
    desktop_news.refresh_news(Mock(), settings, force=True)
    assert captured == {"open_id": LOCAL_SCHOLAR, "desktop_delivery": True, "force": True}
