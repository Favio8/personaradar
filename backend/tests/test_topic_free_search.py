import gzip
import io
import json
import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import httpx
import pytest
from celery import Celery
from pypdf import PdfWriter
from redis import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.config import Settings
from app.services import topic_search_runtime as runtime
from app.services.topic_free_sources import (
    balanced_sources,
    classify,
    collect_free_sources,
    crossref,
    deduplicate,
    extract_document,
    get_response,
    relevant,
    searx,
)
from app.services.topic_sources import collect_sources


def test_free_mode_never_falls_back_to_paid_search():
    config = Settings(topic_search_mode="free", topic_tavily_api_key="unused-test")
    with (
        patch("app.services.topic_sources.get_settings", return_value=config),
        patch(
            "app.services.topic_free_sources.collect_free_sources", return_value=([], ["来源故障"])
        ),
        patch("app.services.topic_sources.search_web") as legacy_web,
        patch("app.services.topic_sources.search_papers") as legacy_papers,
    ):
        assert collect_sources(["in-sensor computing"], ["paper", "web"])[0] == []
    legacy_web.assert_not_called()
    legacy_papers.assert_not_called()


@pytest.mark.parametrize("failure", ["challenge", "access_restricted", "restricted_document"])
def test_collection_retains_body_failure_reason_and_valid_excerpt(failure):
    row = {
        "title": "In-sensor computing materials",
        "url": "https://example.org/research",
        "content": "In-sensor computing integrates material sensing and computation.",
        "kind": "web",
        "evidence_level": "search_snippet",
    }
    coordinator = MagicMock()
    coordinator.remaining.return_value = 60
    coordinator.search.return_value = [row]
    coordinator.diagnostics = []
    with (
        patch("app.services.topic_free_sources.SearchRuntime", return_value=coordinator),
        patch("app.services.topic_free_sources.public_fetch") as fetch,
    ):
        if failure == "access_restricted":
            response = httpx.Response(403, request=httpx.Request("GET", row["url"]))
            fetch.side_effect = httpx.HTTPStatusError(
                "restricted", request=response.request, response=response
            )
        elif failure == "restricted_document":
            fetch.return_value = (
                (
                    "<html>高度机密，仅供客户专属使用。"
                    + "In-sensor computing progress. " * 20
                    + "</html>"
                ).encode(),
                "text/html",
            )
        else:
            fetch.return_value = (b"<html>verify you are human</html>", "text/html")
        sources, _ = collect_free_sources(["in-sensor computing"], ["web"])
    assert len(sources) == 1
    if failure == "restricted_document":
        assert sources[0]["citable"] is False
        assert sources[0]["content"] == ""
        assert sources[0]["evidence_level"] == "metadata"
        return
    assert sources[0]["fetch_status"] == failure
    assert sources[0]["content"] == row["content"]
    assert sources[0]["evidence_level"] == "search_snippet"


def test_observation_resume_handles_unicode_line_separators(tmp_path):
    from scripts.evaluate_topic_search import read_records

    path = tmp_path / "observation.jsonl"
    row = {"topic": "Flexible sensors", "content": "paragraph\u2028line\u2029break"}
    path.write_text(json.dumps(row, ensure_ascii=False) + "\n{unfinished", encoding="utf-8")
    assert read_records(path) == [row]


def test_chinese_journal_aliases_and_reposted_catalogs():
    rows = [
        {"title": "全固态电池界面的研究进展 - 物理化学学报", "url": "https://example.org/article"},
        {"title": "全固态电池界面的研究进展", "url": "https://example.org/CN/10.3866/test"},
    ]
    assert len(deduplicate(rows)) == 2  # A title alias alone cannot establish identity.
    text = "Carbon capture research report. " * 20 + "Reasons to Buy. Market forecast."
    row = {
        "title": "Carbon capture materials research report",
        "url": "https://example.org/news",
        "kind": "news",
    }
    with patch("app.services.topic_free_sources.trafilatura.extract", return_value=text):
        result = extract_document(b"<html>press release</html>", "text/html", row)
    assert result["document_type"] == "catalog"
    assert result["citable"] is False


def test_garbled_body_retains_original_search_excerpt():
    row = {
        "title": "A sensor chip",
        "content": "Valid original excerpt",
        "evidence_level": "search_snippet",
    }
    with patch(
        "app.services.topic_free_sources.trafilatura.extract", return_value="bad \ufffd" * 100
    ):
        result = extract_document(b"<html>wrong encoding</html>", "text/html", row)
    assert result["fetch_status"] == "encoding_error"
    assert result["content"] == row["content"]
    assert result["evidence_level"] == "search_snippet"


def test_material_and_system_angles_share_final_evidence_slots():
    rows = [
        {
            "title": f"Evidence {q}-{i}",
            "url": f"https://example.org/{q}/{i}",
            "query_index": q,
            "citable": True,
        }
        for q in range(4)
        for i in range(20)
    ]
    result = balanced_sources(rows)
    assert len(result) == 64  # The shared quality gate chooses the final 24.
    assert [sum(r["query_index"] == q for r in result) for q in range(4)] == [16] * 4


def test_streamed_gzip_provider_is_decoded_exactly_once():
    def respond(request):
        return httpx.Response(
            200, headers={"content-encoding": "gzip"}, content=gzip.compress(b'{"ok":true}')
        )

    client = httpx.Client(transport=httpx.MockTransport(respond))
    with patch("app.services.topic_free_sources.httpx.Client", return_value=client):
        result = get_response(runtime.SearchRuntime(MagicMock()), "https://api.crossref.org/works")
    assert result.json() == {"ok": True}


def test_doi_html_pdf_and_repository_collapse_to_best_evidence():
    rows = [
        {
            "title": "Near-sensor and in-sensor computing",
            "url": "https://doi.org/10.1038/s41928-020-00501-9",
            "evidence_level": "metadata",
        },
        {
            "title": "Near-sensor and in-sensor computing - Nature Electronics",
            "url": "https://www.nature.com/articles/s41928-020-00501-9.pdf",
            "doi": "10.1038/s41928-020-00501-9",
            "evidence_level": "search_snippet",
        },
        {
            "title": "PDF Near-sensor and in-sensor computing - Hong Kong Polytechnic University",
            "url": "https://ira.lib.polyu.edu.hk/copy.pdf",
            "doi": "10.1038/s41928-020-00501-9",
            "evidence_level": "document_excerpt",
        },
    ]
    selected = deduplicate(rows)
    assert len(selected) == 1
    assert selected[0]["evidence_level"] == "document_excerpt"


def test_repository_paper_never_becomes_industry_report():
    row = {
        "title": "Near-sensor and in-sensor computing",
        "kind": "web",
        "document_type": "report_candidate",
    }
    text = "Abstract. Institute research. Journal paper. " + "sensor computing market " * 100
    text += " Contents. Recommendations. References."
    with patch("app.services.topic_free_sources.trafilatura.extract", return_value=text):
        result = extract_document(b"<html>research</html>", "text/html", row)
    assert result["kind"] == "paper"


def test_news_referencing_doi_keeps_news_classification():
    text = "Journal news DOI 10.1038/example. " + "Scientific discoveries and results. " * 50
    row = {"title": "Scientific progress", "kind": "news"}
    with patch("app.services.topic_free_sources.trafilatura.extract", return_value=text):
        result = extract_document(b"<html>news</html>", "text/html", row)
    assert result["kind"] == "news"


def test_duplicate_retains_repository_mirror_for_body_fallback():
    row = {
        "title": "Near-sensor computing",
        "url": "https://nature.com/a",
        "doi": "10.1038/synthetic-mirror",
        "evidence_level": "search_snippet",
    }
    result = deduplicate([row, {**row, "url": "https://university.edu/paper.pdf"}])
    assert len(result) == 1
    assert result[0]["alternate_urls"] == ["https://university.edu/paper.pdf"]


def test_topic_relevance_rejects_adjacent_network_and_accepts_synonym():
    assert relevant({"title": "感存算一体视觉芯片"}, "感算一体 材料")
    assert not relevant({"title": "通感算一体化网络报告"}, "感算一体 材料")


def test_pdf_is_not_automatically_industry_and_catalog_not_evidence():
    row = {
        "title": "产业报告",
        "content": "报告目录 订购",
        "url": "https://example.org/a.pdf",
        "kind": "industry",
    }
    assert classify(row)["citable"] is False
    row.update(title="Near sensor computing", content="research", url="https://nature.com/a.pdf")
    assert classify(row)["kind"] == "paper"


def test_blank_scanned_pdf_keeps_snippet_level():
    pdf = PdfWriter()
    pdf.add_blank_page(width=100, height=100)
    buffer = io.BytesIO()
    pdf.write(buffer)
    row = {"evidence_level": "search_snippet", "kind": "web"}
    result = extract_document(buffer.getvalue(), "application/pdf", row)
    assert result["fetch_status"] == "no_text"
    assert result["evidence_level"] == "search_snippet"


def test_challenge_is_not_body():
    result = extract_document(
        b"<html>Just a moment... checking your browser</html>",
        "text/html",
        {"evidence_level": "search_snippet"},
    )
    assert result["fetch_status"] == "challenge"


def test_crossref_missing_date_and_abstract_are_metadata():
    response = httpx.Response(
        200,
        json={
            "message": {
                "items": [
                    {
                        "title": ["Sensor computing"],
                        "DOI": "10.1/a",
                        "type": "journal-article",
                        "published": None,
                        "abstract": None,
                    },
                    {"title": ["Decision letter"], "DOI": "10.1/b", "type": "peer-review"},
                ]
            }
        },
    )
    with patch("app.services.topic_free_sources.get_response", return_value=response):
        rows, _ = crossref(runtime.SearchRuntime(MagicMock()), "sensor computing")
    assert len(rows) == 1 and rows[0]["citable"] is False
    assert rows[0]["evidence_level"] == "metadata"


def test_searx_preserves_partial_results_and_exact_engine():
    response = httpx.Response(
        200,
        json={
            "results": [
                {"title": "Sensor computing", "url": "https://example.org/a", "content": "research"}
            ],
            "unresponsive_engines": [["duckduckgo", "timeout"]],
        },
    )
    with patch("app.services.topic_free_sources.get_response", return_value=response) as get:
        rows, warning = searx(
            runtime.SearchRuntime(MagicMock()), "sensor computing", "duckduckgo", "web"
        )
    assert rows and warning
    assert get.call_args.kwargs["params"]["engines"] == "duckduckgo"
    assert "categories" not in get.call_args.kwargs["params"]


def test_redis_failure_never_calls_provider():
    client = MagicMock()
    client.get.side_effect = RedisConnectionError()
    fetch = MagicMock()
    rows = runtime.SearchRuntime(client).search("duckduckgo", "q", "web", "en", fetch)
    assert not rows
    fetch.assert_not_called()


@pytest.fixture
def shared():
    client = Redis.from_url(
        os.environ.get("TOPIC_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"),
        decode_responses=True,
        socket_timeout=2,
        socket_connect_timeout=2,
    )
    client.ping()
    prefix = "topic-search-test:" + uuid.uuid4().hex + ":"
    settings = Settings(
        topic_ddg_interval=0.1, topic_crossref_interval=0.1, topic_search_budget_seconds=30
    )
    with (
        patch.object(runtime, "PREFIX", prefix),
        patch.object(runtime, "get_settings", return_value=settings),
    ):
        yield client
    keys = list(client.scan_iter(prefix + "*"))
    if keys:
        client.delete(*keys)
    client.close()


@pytest.mark.integration
def test_40_identical_searches_coalesce_and_40_distinct_are_preserved(shared):
    calls = []

    def search(query):
        def fetch():
            calls.append(query)
            time.sleep(0.03)
            return [{"title": query, "url": "https://example.org/" + query}], None

        return runtime.SearchRuntime(shared).search("crossref", query, "paper", "en", fetch)

    with ThreadPoolExecutor(max_workers=40) as pool:
        same = list(pool.map(search, ["same"] * 40))
    assert calls == ["same"] and all(r[0]["title"] == "same" for r in same)
    with ThreadPoolExecutor(max_workers=40) as pool:
        distinct = list(pool.map(search, [str(i) for i in range(40)]))
    assert len(calls) == 41
    assert {r[0]["title"] for r in distinct} == {str(i) for i in range(40)}
    assert shared.zcard(runtime.PREFIX + "active") == 0


@pytest.mark.integration
def test_429_shared_cooldown_stale_cache_and_no_failure_poison(shared):
    search = runtime.SearchRuntime(shared)
    rows = search.search("duckduckgo", "q", "web", "en", lambda: ([{"title": "old"}], None))
    assert rows
    key = next(k for k in shared.scan_iter(runtime.PREFIX + "query:*") if not k.endswith(":lock"))
    entry = json.loads(shared.get(key))
    entry["fresh_until"] = 0
    shared.set(key, json.dumps(entry), ex=604800)

    def limited():
        raise runtime.SourceFailure("429", cooldown=True, retry_after=120)

    result = runtime.SearchRuntime(shared).search("duckduckgo", "q", "web", "en", limited)
    assert result[0]["cache_status"] == "stale"
    assert shared.ttl(runtime.PREFIX + "duckduckgo:cool") > 100
    fetch = MagicMock()
    assert runtime.SearchRuntime(shared).search("duckduckgo news", "new", "news", "en", fetch) == []
    fetch.assert_not_called()


@pytest.mark.integration
def test_transport_retry_is_bounded_and_budget_counts(shared):
    fetch = MagicMock(side_effect=httpx.ConnectError("offline"))
    search = runtime.SearchRuntime(shared)
    assert search.search("crossref", "q", "paper", "en", fetch) == []
    assert search.requests == fetch.call_count == 2
    assert not list(shared.scan_iter(runtime.PREFIX + "query:*"))


@pytest.mark.integration
def test_malformed_provider_response_uses_old_evidence(shared):
    runtime.SearchRuntime(shared).search(
        "crossref", "q", "paper", "en", lambda: ([{"title": "old"}], None)
    )
    key = next(k for k in shared.scan_iter(runtime.PREFIX + "query:*") if not k.endswith(":lock"))
    value = json.loads(shared.get(key))
    value["fresh_until"] = 0
    shared.set(key, json.dumps(value), ex=604800)
    result = runtime.SearchRuntime(shared).search(
        "crossref", "q", "paper", "en", MagicMock(side_effect=ValueError("bad JSON"))
    )
    assert result[0]["cache_status"] == "stale"


@pytest.mark.integration
def test_expired_source_lease_recovers_and_http_retry_after_is_honored(shared):
    shared.zadd(runtime.PREFIX + "active", {"crashed": time.time() - 1})
    shared.set(runtime.PREFIX + "crossref:active", "crashed", px=1)
    time.sleep(0.01)
    response = httpx.Response(
        429,
        headers={"Retry-After": "120"},
        request=httpx.Request("GET", "https://api.crossref.org/works"),
    )
    search = runtime.SearchRuntime(shared)
    assert search.search("crossref", "q", "paper", "en", response.raise_for_status) == []
    assert shared.ttl(runtime.PREFIX + "crossref:cool") > 100
    assert shared.zcard(runtime.PREFIX + "active") == 0
    assert not shared.exists(runtime.PREFIX + "crossref:active")


@pytest.mark.integration
def test_two_worker_processes_40_celery_jobs_share_cache_and_keep_distinct_results(shared):
    prefix = runtime.PREFIX + "celery:"
    app = Celery(
        "topic_load",
        broker=os.environ.get("TOPIC_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"),
        backend=os.environ.get("TOPIC_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"),
    )
    app.conf.update(
        broker_transport_options={"global_keyprefix": prefix},
        result_backend_transport_options={"global_keyprefix": prefix},
    )
    env = {**os.environ, "PYTHONPATH": "."}
    workers = [
        subprocess.Popen(
            [sys.executable, "tests/helpers/topic_load_worker.py", prefix],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(2)
    ]
    try:
        for queries in (["shared"] * 40, [str(i) for i in range(40)]):
            tasks = [app.send_task("topic_load.search", args=[q], queue=prefix) for q in queries]
            results = [task.get(timeout=60) for task in tasks]
            assert [r[0]["title"] for r in results] == queries
        assert int(shared.get(prefix + "source_calls:shared")) == 1
        assert all(int(shared.get(prefix + "source_calls:" + str(i))) == 1 for i in range(40))
    finally:
        for worker in workers:
            worker.terminate()
        for worker in workers:
            worker.wait(timeout=10)
        app.close()
