import os
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.api.security import require_member
from app.core.config import Settings, get_settings
from app.core.workspace_settings import FIELDS, SECRETS, Section, save_section
from app.services.llm_service import (
    LlmConfigurationError,
    LlmUnavailableError,
    check_llm_config,
    probe_ollama_readiness,
)

router = APIRouter(prefix="/api/member/workspace-settings", dependencies=[Depends(require_member)])
Config = Annotated[Settings, Depends(get_settings)]


class ModelInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    provider: Literal["ollama", "openai"]
    base_url: str = Field(min_length=1, max_length=2048)
    model: str = Field(min_length=1, max_length=256)
    vision_model: str = Field(default="", max_length=256)
    api_key: SecretStr | None = Field(default=None, max_length=2048)


class ZoteroInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    mode: Literal["disabled", "local", "web"]
    library_id: str = Field(default="", max_length=64)
    api_key: SecretStr | None = Field(default=None, max_length=256)


def public_settings(settings: Settings) -> dict[str, object]:
    return {
        field: getattr(settings, field)
        for fields in FIELDS.values()
        for field in fields
        if field not in SECRETS
    } | {
        "openai_key_set": bool(settings.openai_api_key.get_secret_value()),
        "zotero_key_set": bool(settings.zotero_api_key.get_secret_value()),
        "zotero_local_base_url": settings.zotero_local_base_url,
        "desktop_ollama_url": os.environ.get("PERSONARADAR_MODEL_HOST")
        if settings.desktop_managed
        else None,
    }


def persist(section: Section, candidate: Settings) -> dict[str, object]:
    values = {}
    for name in FIELDS[section]:
        value = getattr(candidate, name)
        values[name] = value.get_secret_value() if isinstance(value, SecretStr) else value
    if section == "model" and values.get("ollama_base_url") == os.environ.get(
        "PERSONARADAR_MODEL_HOST"
    ):
        values.pop("ollama_base_url", None)
    save_section(candidate, section, values)
    return public_settings(candidate)


def model_candidate(settings: Settings, data: ModelInput) -> Settings:
    url = data.base_url.rstrip("/")
    try:
        parts = urlsplit(url)
        valid = (
            parts.scheme in {"http", "https"}
            and parts.hostname
            and not parts.username
            and parts.password is None
            and not parts.query
            and not parts.fragment
        )
        _ = parts.port
    except ValueError:
        valid = False
    if not valid or any(c.isspace() for c in url):
        raise HTTPException(422, "请填写有效的 HTTP(S) 服务地址，密钥请填入独立字段。")
    if data.provider == "ollama":
        return settings.model_copy(
            update={
                "llm_provider": data.provider,
                "ollama_base_url": url,
                "minicpm_text_model": data.model,
                "minicpm_vision_model": data.vision_model,
            }
        )
    key = data.api_key or settings.openai_api_key
    if (url != settings.openai_base_url.rstrip("/") and not data.api_key) or not key:
        raise HTTPException(422, "请为此服务地址输入 API Key。")
    return settings.model_copy(
        update={
            "llm_provider": data.provider,
            "openai_base_url": url,
            "openai_model": data.model,
            "openai_api_key": key,
        }
    )


@router.get("")
def read_settings(settings: Config) -> dict[str, object]:
    return public_settings(settings)


def _desktop_model_setup() -> None:
    if not os.environ.get("PERSONARADAR_MODEL_HOST"):
        raise HTTPException(404, "模型安装仅在独立桌面版开放")


@router.get("/local-models", dependencies=[Depends(_desktop_model_setup)])
def local_model_status(settings: Config) -> dict[str, Any]:
    from app.services.desktop_models import status

    return status(settings)


@router.post(
    "/local-models/{action}", status_code=202, dependencies=[Depends(_desktop_model_setup)]
)
def change_model_installation(action: Literal["download", "pause"]) -> dict[str, bool]:
    from app.services import desktop_models

    if action == "download":
        desktop_models.start()
    else:
        desktop_models.pause()
    return {"accepted": True}


@router.put("/model")
def save_model(data: ModelInput, settings: Config) -> dict[str, object]:
    return persist("model", model_candidate(settings, data))


@router.post("/model/test")
def test_model(
    settings: Config, data: ModelInput | None = None, text_only: bool = False
) -> dict[str, str]:
    candidate = model_candidate(settings, data) if data else settings
    try:
        if candidate.llm_provider == "ollama":
            probe_ollama_readiness(
                candidate, require_vision=bool(candidate.minicpm_vision_model) and not text_only
            )
        else:
            check_llm_config(candidate)
            response = httpx.get(
                candidate.openai_base_url.rstrip("/") + "/models",
                headers={"Authorization": "Bearer " + candidate.openai_api_key.get_secret_value()},
                timeout=8,
                trust_env=False,
            )
            response.raise_for_status()
            models = {row["id"] for row in response.json()["data"]}
            if candidate.openai_model not in models:
                raise HTTPException(422, "服务可达，模型列表中没有该模型。")
    except (LlmConfigurationError, LlmUnavailableError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(422, f"模型列表请求返回 HTTP {exc.response.status_code}。") from exc
    except (httpx.RequestError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(422, "无法读取模型列表，请检查地址及服务状态。") from exc
    return {"detail": "已连接，模型列表包含配置的模型。"}


@router.put("/zotero")
def save_zotero(data: ZoteroInput, settings: Config) -> dict[str, object]:
    updates: dict[str, object] = {"zotero_mode": data.mode}
    if data.mode == "web":
        if not data.library_id.isascii() or not data.library_id.isdecimal():
            raise HTTPException(422, "请填写数字形式的 Zotero 个人库 ID。")
        key = data.api_key or settings.zotero_api_key
        if not key or (data.library_id != settings.zotero_library_id and not data.api_key):
            raise HTTPException(422, "请为此个人库输入 Zotero Web API Key。")
        updates.update(zotero_api_key=key, zotero_library_id=data.library_id)
    return persist("zotero", settings.model_copy(update=updates))
