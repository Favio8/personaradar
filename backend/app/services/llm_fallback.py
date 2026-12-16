"""Redis-backed provider state for LLM model fallback.

Manages the active provider (primary vs fallback), consecutive failure counter,
and model name in use — all shared across Celery worker processes.

Provider, model, and last-switch timestamp are stored atomically in a single
JSON key (``_KEY_STATE``) so concurrent readers never observe a half-switched
provider/model pair. Legacy individual keys are still read safely as a fallback
and cleaned up on switch/reset.
"""

import json
import time
from typing import cast

from redis import Redis

from app.core.config import get_settings

_PREFIX = "llm:provider"
_KEY_STATE = f"{_PREFIX}:state"
_KEY_ACTIVE = f"{_PREFIX}:active"
_KEY_FAILURES = f"{_PREFIX}:consecutive_failures"
_KEY_MODEL = f"{_PREFIX}:model_in_use"
_KEY_LAST_SWITCH = f"{_PREFIX}:last_switch_at"

PROVIDER_PRIMARY = "primary"
PROVIDER_FALLBACK = "fallback"


def _client() -> Redis:
    from app.core.redis import get_redis

    return get_redis(decode_responses=True)


def _primary_model() -> str:
    return get_settings().openai_model


def _default_model_for(provider: str) -> str:
    settings = get_settings()
    if provider == PROVIDER_FALLBACK and settings.fallback_openai_model:
        return settings.fallback_openai_model
    return settings.openai_model


def _read_state_payload() -> dict[str, object] | None:
    raw = cast("str | None", _client().get(_KEY_STATE))
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def active_state() -> tuple[str, str]:
    """Atomically read the active ``(provider, model)`` pair."""
    payload = _read_state_payload()
    if payload is not None:
        raw_provider = payload.get("provider")
        provider = PROVIDER_FALLBACK if raw_provider == PROVIDER_FALLBACK else PROVIDER_PRIMARY
        raw_model = payload.get("model")
        model = (
            raw_model
            if isinstance(raw_model, str) and raw_model
            else _default_model_for(provider)
        )
        return provider, model

    # Backward-compatible read of legacy separate keys.
    client = _client()
    raw_active = cast("str | None", client.get(_KEY_ACTIVE))
    raw_model = cast("str | None", client.get(_KEY_MODEL))
    provider = PROVIDER_FALLBACK if raw_active == PROVIDER_FALLBACK else PROVIDER_PRIMARY
    model = raw_model or _default_model_for(provider)
    return provider, model


def active_provider() -> str:
    return active_state()[0]


def model_in_use() -> str:
    return active_state()[1]


def consecutive_failures() -> int:
    val = cast("str | None", _client().get(_KEY_FAILURES))
    return int(val) if val else 0


_INCR_WITH_EXPIRE_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
return count
"""


def increment_failure() -> int:
    client = _client()
    try:
        return int(client.eval(_INCR_WITH_EXPIRE_SCRIPT, 1, _KEY_FAILURES, 600))
    except AttributeError:
        cnt = int(client.incr(_KEY_FAILURES))
        client.expire(_KEY_FAILURES, 600)
        return cnt


def clear_failures() -> None:
    _client().delete(_KEY_FAILURES)


def _write_state(provider: str, model: str) -> None:
    client = _client()
    payload = json.dumps(
        {
            "provider": provider,
            "model": model,
            "last_switch_at": time.time(),
        }
    )
    client.set(_KEY_STATE, payload)
    client.delete(_KEY_FAILURES, _KEY_ACTIVE, _KEY_MODEL, _KEY_LAST_SWITCH)


def switch_to_fallback() -> None:
    settings = get_settings()
    _write_state(PROVIDER_FALLBACK, settings.fallback_openai_model)


def switch_to_primary() -> None:
    settings = get_settings()
    _write_state(PROVIDER_PRIMARY, settings.openai_model)


def last_switch_at() -> float:
    payload = _read_state_payload()
    if payload is not None:
        raw_ts = payload.get("last_switch_at")
        if isinstance(raw_ts, (int, float)):
            return float(raw_ts)
        if isinstance(raw_ts, str):
            try:
                return float(raw_ts)
            except ValueError:
                return 0.0
    val = cast("str | None", _client().get(_KEY_LAST_SWITCH))
    return float(val) if val else 0.0


def reset() -> None:
    _client().delete(_KEY_STATE, _KEY_ACTIVE, _KEY_FAILURES, _KEY_MODEL, _KEY_LAST_SWITCH)
