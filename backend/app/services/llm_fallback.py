"""Redis-backed provider state for LLM model fallback.

Manages the active provider (primary vs fallback), consecutive failure counter,
and model name in use — all shared across Celery worker processes.
"""

import time
from collections.abc import Generator
from contextlib import contextmanager
from typing import cast

from redis import Redis

from app.core.config import get_settings

_PREFIX = "llm:provider"
_KEY_ACTIVE = f"{_PREFIX}:active"
_KEY_FAILURES = f"{_PREFIX}:consecutive_failures"
_KEY_MODEL = f"{_PREFIX}:model_in_use"
_KEY_LAST_SWITCH = f"{_PREFIX}:last_switch_at"

PROVIDER_PRIMARY = "primary"
PROVIDER_FALLBACK = "fallback"


def _client() -> Redis:
    from app.core.redis import get_redis

    return get_redis(decode_responses=True)


def active_provider() -> str:
    val = cast("str | None", _client().get(_KEY_ACTIVE))
    return PROVIDER_FALLBACK if val == PROVIDER_FALLBACK else PROVIDER_PRIMARY


def model_in_use() -> str:
    val = cast("str | None", _client().get(_KEY_MODEL))
    return val or _primary_model()


def _primary_model() -> str:
    return get_settings().openai_model


def _fallback_model() -> str:
    return get_settings().fallback_openai_model


def consecutive_failures() -> int:
    val = cast("str | None", _client().get(_KEY_FAILURES))
    return int(val) if val else 0


def increment_failure() -> int:
    cnt = _client().incr(_KEY_FAILURES)
    _client().expire(_KEY_FAILURES, 600)
    return cnt


def clear_failures() -> None:
    _client().delete(_KEY_FAILURES)


def switch_to_fallback() -> None:
    settings = get_settings()
    _client().set(_KEY_ACTIVE, PROVIDER_FALLBACK)
    _client().set(_KEY_MODEL, settings.fallback_openai_model)
    _client().set(_KEY_LAST_SWITCH, str(time.time()))
    clear_failures()


def switch_to_primary() -> None:
    settings = get_settings()
    _client().set(_KEY_ACTIVE, PROVIDER_PRIMARY)
    _client().set(_KEY_MODEL, settings.openai_model)
    _client().set(_KEY_LAST_SWITCH, str(time.time()))
    clear_failures()


def last_switch_at() -> float:
    val = cast("str | None", _client().get(_KEY_LAST_SWITCH))
    return float(val) if val else 0.0


def reset() -> None:
    _client().delete(_KEY_ACTIVE, _KEY_FAILURES, _KEY_MODEL, _KEY_LAST_SWITCH)


@contextmanager
def using_fallback() -> Generator[None, None, None]:
    """Temporarily force fallback provider within a context (for recovery test)."""
    previous = active_provider()
    switch_to_fallback()
    try:
        yield
    finally:
        if previous == PROVIDER_PRIMARY:
            switch_to_primary()
