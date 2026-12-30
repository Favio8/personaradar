"""User-initiated installation of the two official models into the local Ollama service."""

import json
import os
import shutil
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any

import httpx

from app.core.config import Settings

MODELS = ("openbmb/minicpm5-2b:2b", "openbmb/minicpm-v4.7:1b")
MODEL_BYTES = dict(zip(MODELS, (1_561_319_547, 1_782_122_856), strict=True))
_lock = Lock()
_cancel = Event()
_progress: dict[str, Any] = {"phase": "idle"}


def _host() -> str:
    from app.core.workspace_settings import resolve_bundled_model_host

    return resolve_bundled_model_host() or os.environ["PERSONARADAR_MODEL_HOST"]


def installed() -> set[str]:
    response = httpx.get(_host() + "/api/tags", trust_env=False, timeout=4)
    response.raise_for_status()
    return {item["name"] for item in response.json()["models"]}


def _model_present(model: str, present: set[str]) -> bool:
    candidates = {model, f"{model}:latest"} if ":" not in model else {model}
    return bool(candidates & present)


def status(settings: Settings | None = None) -> dict[str, Any]:
    with _lock:
        result = dict(_progress)
    result.update(
        engine=os.environ.get("PERSONARADAR_MODEL_ENGINE", "system"),
        model_count=len(MODELS),
        configured_text_ready=None,
        configured_vision_ready=None,
    )
    active_host = False
    try:
        host = _host()
        active_host = bool(
            settings
            and settings.llm_provider == "ollama"
            and settings.ollama_base_url.rstrip("/") == host.rstrip("/")
        )
        if active_host:
            result.update(
                configured_text_ready=False,
                configured_vision_ready=False,
            )
        present = installed()
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        message = "系统 Ollama 未连接。请重新打开它，或退出并重新启动 PersonaRadar 以使用内置引擎。"
        return {
            **result,
            "available": False,
            "models": [],
            "detail": message
            if result["engine"] == "system"
            else "内置模型引擎未就绪，请重新启动工作台。",
        }
    if active_host and settings:
        result.update(
            configured_text_ready=_model_present(settings.minicpm_text_model, present),
            configured_vision_ready=not settings.minicpm_vision_model
            or _model_present(settings.minicpm_vision_model, present),
        )
    return {
        **result,
        "available": True,
        "models": [
            {"name": model, "installed": _model_present(model, present)} for model in MODELS
        ],
    }


def _set(**values: Any) -> None:
    with _lock:
        _progress.clear()
        _progress.update(values)


def _pull() -> None:
    try:
        present = installed()
        storage = os.environ.get("PERSONARADAR_MODEL_STORAGE")
        if storage:
            path = Path(storage)
            path.mkdir(parents=True, exist_ok=True)
            needed = sum(MODEL_BYTES[m] for m in MODELS if m not in present)
            partial = any((path / "blobs").glob("*-partial*"))
            free = shutil.disk_usage(path).free
            if needed and free < 120_000_000 + (0 if partial else needed):
                _failure("disk")
                return
        complete_bytes = sum(MODEL_BYTES[m] for m in MODELS if m in present)
        total_bytes = sum(MODEL_BYTES.values())
        with httpx.Client(trust_env=False, timeout=httpx.Timeout(120, connect=5)) as client:
            for index, model in enumerate(MODELS, 1):
                if model in present:
                    continue
                if _cancel.is_set():
                    break
                progress = {
                    "phase": "downloading",
                    "model": model,
                    "model_index": index,
                    "total": total_bytes,
                    "completed": complete_bytes,
                }
                _set(**progress)
                layers: dict[str, int] = {}
                with client.stream(
                    "POST", _host() + "/api/pull", json={"model": model, "stream": True}
                ) as response:
                    if not response.is_success:
                        response.read()
                        _failure(_error_code(response.text, response.status_code))
                        return
                    for line in response.iter_lines():
                        if _cancel.is_set():
                            break
                        if not line:
                            continue
                        event = json.loads(line)
                        if event.get("error"):
                            _failure(_error_code(str(event["error"])))
                            return
                        if event.get("digest") and event.get("total"):
                            key = str(event["digest"])
                            layers[key] = max(layers.get(key, 0), int(event.get("completed") or 0))
                        progress["completed"] = min(
                            total_bytes, complete_bytes + sum(layers.values())
                        )
                        _set(**progress)
                complete_bytes += MODEL_BYTES[model]
        if _cancel.is_set():
            _set(phase="paused")
        elif set(MODELS) <= installed():
            _set(phase="complete")
        else:
            _set(phase="failed", detail="模型文件尚未就绪，可以继续下载。")
    except OSError:
        _failure("disk")
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        _failure("network")
    except Exception:
        _failure("network")


def _error_code(raw: str, status_code: int = 0) -> str:
    text = raw.casefold()
    if any(s in text for s in ("no space", "disk full", "not enough space", "磁盘空间")):
        return "disk"
    if any(
        s in text for s in ("newer version", "upgrade ollama", "update ollama", "version of ollama")
    ):
        return "version"
    if status_code == 404 or "manifest does not exist" in text or "model not found" in text:
        return "tag"
    return "network"


def _failure(code: str) -> None:
    reasons = {
        "disk": "模型所在磁盘空间不足。请腾出空间后重试。",
        "version": (
            "当前 Ollama 版本无法加载该模型。请升级系统 Ollama，"
            "或退出该服务后重启 PersonaRadar。"
        ),
        "tag": "模型仓库没有返回所选官方标签。请核对模型版本后重试。",
        "network": "无法完成模型仓库连接。请检查网络后重试，已下载的分层会复用。",
    }
    _set(phase="failed", error_code=code, detail=reasons[code])


_resume_requested = False


def _run_download() -> None:
    global _resume_requested
    while True:
        _pull()
        with _lock:
            if not _resume_requested or _progress.get("phase") == "complete":
                _resume_requested = False
                return
            _resume_requested = False
            _cancel.clear()
            _progress.clear()
            _progress["phase"] = "downloading"


def start() -> None:
    global _resume_requested
    with _lock:
        if _progress.get("phase") == "downloading":
            _resume_requested = _cancel.is_set()
            return
        _resume_requested = False
        _cancel.clear()
        _progress.clear()
        _progress["phase"] = "downloading"
        Thread(target=_run_download, name="desktop-model-download", daemon=True).start()


def pause() -> None:
    global _resume_requested
    with _lock:
        _resume_requested = False
        _cancel.set()
