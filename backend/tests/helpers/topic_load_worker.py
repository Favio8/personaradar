"""Disposable Celery worker for real Redis/process isolation acceptance."""

import os
import sys
import time

from celery import Celery
from redis import Redis

from app.core.config import Settings
from app.services import topic_search_runtime as runtime

prefix = sys.argv[1]
client = Redis.from_url(
    os.environ.get("TOPIC_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"), decode_responses=True
)
runtime.PREFIX = prefix + "search:"
runtime.get_settings = lambda: Settings(topic_crossref_interval=0.1, topic_search_budget_seconds=30)
app = Celery(
    "topic_load",
    broker=os.environ.get("TOPIC_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"),
    backend=os.environ.get("TOPIC_TEST_REDIS_URL", "redis://127.0.0.1:6379/15"),
)
app.conf.update(
    broker_transport_options={"global_keyprefix": prefix},
    result_backend_transport_options={"global_keyprefix": prefix},
    worker_prefetch_multiplier=1,
    task_acks_late=True,
)


@app.task(name="topic_load.search")
def search(query):
    def fetch():
        client.incr(prefix + "source_calls:" + query)
        time.sleep(0.03)
        return [{"title": query, "url": "https://example.org/" + query}], None

    return runtime.SearchRuntime(client).search("crossref", query, "paper", "en", fetch)


app.worker_main(
    [
        "worker",
        "--pool=solo",
        "--concurrency=1",
        "--queues=" + prefix,
        "--without-gossip",
        "--without-mingle",
        "--without-heartbeat",
        "--loglevel=ERROR",
    ]
)
