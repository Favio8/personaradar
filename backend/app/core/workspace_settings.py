"""Atomic single-user preferences shared by the API and scan workers."""

import json
import logging
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, TypeAdapter, ValidationError

from app.core.config import Settings

logger = logging.getLogger(__name__)

Section = Literal["model", "zotero", "paper_sources", "feishu"]
FIELDS: dict[Section, tuple[str, ...]] = {
    "model": (
        "llm_provider",
        "ollama_base_url",
        "minicpm_text_model",
        "minicpm_vision_model",
        "openai_base_url",
        "openai_model",
        "openai_api_key",
    ),
    "zotero": (
        "zotero_mode",
        "zotero_library_id",
        "zotero_api_key",
        "zotero_web_pdf_strategy",
        "zotero_webdav_url",
        "zotero_webdav_username",
        "zotero_webdav_password",
    ),
    "paper_sources": (
        "semantic_scholar_api_key",
        "openalex_api_key",
        "pubmed_api_key",
        "crossref_mailto",
    ),
    "feishu": (
        "feishu_notification_mode",
        "feishu_domain",
        "feishu_app_id",
        "feishu_app_secret",
        "feishu_recipient_open_id",
        "feishu_webhook_url",
        "feishu_webhook_signing_secret",
    ),
}
SECRETS = {
    "openai_api_key",
    "zotero_api_key",
    "zotero_webdav_password",
    "semantic_scholar_api_key",
    "openalex_api_key",
    "pubmed_api_key",
    "feishu_app_secret",
    "feishu_webhook_signing_secret",
}

_FIELD_ADAPTERS: dict[str, TypeAdapter[Any]] = {
    name: TypeAdapter(Settings.model_fields[name].annotation)
    for names in FIELDS.values()
    for name in names
}

_SECTION_CACHE_LOCK = threading.Lock()
_SECTION_CACHE: dict[Path, tuple[int, int, int, dict[str, object]]] = {}
_MODEL_HOST_CACHE: dict[Path, tuple[int, int, int, str]] = {}
_WRITE_LOCK = threading.Lock()
_FILE_LOCK_TIMEOUT_SECONDS = 10.0


def clear_workspace_settings_cache() -> None:
    with _SECTION_CACHE_LOCK:
        _SECTION_CACHE.clear()
        _MODEL_HOST_CACHE.clear()


def resolve_bundled_model_host() -> str | None:
    """Resolve the active bundled Ollama loopback URL published by desktop supervisor."""
    raw_path = os.environ.get("PERSONARADAR_MODEL_HOST_FILE", "").strip()
    if not raw_path:
        return None
    path = Path(raw_path)
    try:
        stat = path.stat()
    except OSError:
        with _SECTION_CACHE_LOCK:
            _MODEL_HOST_CACHE.pop(path, None)
        return None
    mtime_ns, size, ino = stat.st_mtime_ns, stat.st_size, stat.st_ino
    with _SECTION_CACHE_LOCK:
        cached = _MODEL_HOST_CACHE.get(path)
        if cached is not None and cached[0] == mtime_ns and cached[1] == size and cached[2] == ino:
            return cached[3]
    text: str | None = None
    for attempt in range(6):
        try:
            text = path.read_text(encoding="utf-8").strip()
            break
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == 5:
                return None
            time.sleep(0.02 * (attempt + 1))
        except (OSError, UnicodeError):
            return None
    if not text:
        return None
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or not port
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        return None
    normalized = f"http://127.0.0.1:{port}"
    with _SECTION_CACHE_LOCK:
        _MODEL_HOST_CACHE[path] = (mtime_ns, size, ino, normalized)
    return normalized


@contextmanager
def _section_file_lock(directory: Path, section: str) -> Iterator[None]:
    lock_path = directory / f".{section}.lock"
    with open(lock_path, "a+b") as lock_file:
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        if sys.platform == "win32":
            import msvcrt

            deadline = time.monotonic() + _FILE_LOCK_TIMEOUT_SECONDS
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


def _read_json_file_with_retry(path: Path) -> dict[str, object] | None:
    """Read a JSON dict file with transient Windows PermissionError retries."""
    for attempt in range(6):
        try:
            raw = path.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            return None
        except PermissionError as exc:
            if attempt == 5:
                logger.warning("Ignoring unreadable workspace preference %s: %s", path.name, exc)
                return None
            time.sleep(0.02 * (attempt + 1))
        except (OSError, UnicodeError) as exc:
            logger.warning("Ignoring unreadable workspace preference %s: %s", path.name, exc)
            return None
    try:
        values = json.loads(raw)
    except (ValueError, TypeError) as exc:
        logger.warning("Ignoring unreadable workspace preference %s: %s", path.name, exc)
        return None
    if not isinstance(values, dict):
        logger.warning("Ignoring malformed workspace preference %s", path.name)
        return None
    return values


def read_workspace_preferences(settings: Settings, section: str) -> dict[str, object]:
    """Read an arbitrary workspace preference JSON section safely on Windows/Linux."""
    path = settings.workspace_settings_dir / f"{section}.json"
    return _read_json_file_with_retry(path) or {}


def update_workspace_preferences(
    settings: Settings,
    section: str,
    mutator: Callable[[dict[str, object]], dict[str, object]],
) -> dict[str, object]:
    """Atomically read-modify-write a workspace preference JSON section under lock."""
    directory = settings.workspace_settings_dir
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = directory / f"{section}.json"
    with _WRITE_LOCK, _section_file_lock(directory, section):
        current = _read_json_file_with_retry(target) or {}
        updated = mutator(dict(current))
        _atomic_write_json(directory, target, updated)
        return updated


def _atomic_write_json(directory: Path, target: Path, values: dict[str, object]) -> None:
    fd, filename = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(values, stream)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(8):
            try:
                os.replace(filename, target)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.05 * (attempt + 1))
        with _SECTION_CACHE_LOCK:
            _SECTION_CACHE.pop(target, None)
    finally:
        Path(filename).unlink(missing_ok=True)


def _read_section_cached(path: Path) -> dict[str, object] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        with _SECTION_CACHE_LOCK:
            _SECTION_CACHE.pop(path, None)
        return None
    except OSError as exc:
        logger.warning("Ignoring unreadable workspace preference %s: %s", path.name, exc)
        return None

    mtime_ns, size, ino = stat.st_mtime_ns, stat.st_size, stat.st_ino
    with _SECTION_CACHE_LOCK:
        cached = _SECTION_CACHE.get(path)
        if cached is not None and cached[0] == mtime_ns and cached[1] == size and cached[2] == ino:
            return cached[3]

    values = _read_json_file_with_retry(path)
    if values is None:
        with _SECTION_CACHE_LOCK:
            _SECTION_CACHE.pop(path, None)
        return None
    with _SECTION_CACHE_LOCK:
        _SECTION_CACHE[path] = (mtime_ns, size, ino, values)
    return values


def with_workspace_overrides(base: Settings) -> Settings:
    if not base.single_user_mode:
        return base
    updates: dict[str, object] = {}
    for section, names in FIELDS.items():
        path = base.workspace_settings_dir / f"{section}.json"
        values = _read_section_cached(path)
        if values is None:
            continue
        for name in names:
            if name not in values:
                continue
            raw = values[name]
            if not isinstance(raw, str):
                logger.warning(
                    "Ignoring non-string workspace preference %s.%s", section, name
                )
                continue
            candidate: object = SecretStr(raw) if name in SECRETS else raw
            try:
                validated = _FIELD_ADAPTERS[name].validate_python(candidate)
            except ValidationError as exc:
                logger.warning(
                    "Ignoring invalid workspace preference %s.%s: %s", section, name, exc
                )
                continue
            updates[name] = validated
    if base.desktop_managed and os.environ.get("PERSONARADAR_MODEL_ENGINE") == "bundled":
        live_host = resolve_bundled_model_host()
        if live_host is not None:
            saved_url = updates.get("ollama_base_url")
            if saved_url is None or str(saved_url).rstrip("/") == base.ollama_base_url.rstrip("/"):
                updates["ollama_base_url"] = live_host
    return base.model_copy(update=updates) if updates else base


def save_section(settings: Settings, section: Section, values: dict[str, str]) -> None:
    write_workspace_preferences(
        settings, section, {key: values[key] for key in values if key in FIELDS[section]}
    )


def write_workspace_preferences(
    settings: Settings, section: str, values: dict[str, object]
) -> None:
    directory = settings.workspace_settings_dir
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = directory / f"{section}.json"
    with _WRITE_LOCK, _section_file_lock(directory, section):
        _atomic_write_json(directory, target, values)
