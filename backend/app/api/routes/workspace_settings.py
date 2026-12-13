import os
import re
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
_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$"
)
PaperSourceKind = Literal["semantic_scholar", "openalex", "pubmed", "crossref"]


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
    web_pdf_strategy: Literal["zotero_storage", "webdav", "linked_url", "skip"] | None = None
    webdav_url: str | None = Field(default=None, max_length=1024)
    webdav_username: str | None = Field(default=None, max_length=256)
    webdav_password: SecretStr | None = Field(default=None, max_length=512)
    clear_webdav_password: bool = False


class ZoteroWebDAVTestInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    webdav_url: str | None = Field(default=None, max_length=1024)
    webdav_username: str | None = Field(default=None, max_length=256)
    webdav_password: SecretStr | None = Field(default=None, max_length=512)


class PaperSourcesInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    semantic_scholar_api_key: SecretStr | None = Field(default=None, max_length=512)
    clear_semantic_scholar_api_key: bool = False
    openalex_api_key: SecretStr | None = Field(default=None, max_length=512)
    clear_openalex_api_key: bool = False
    pubmed_api_key: SecretStr | None = Field(default=None, max_length=512)
    clear_pubmed_api_key: bool = False
    crossref_mailto: str | None = Field(default=None, max_length=254)


class PaperSourceTestInput(PaperSourcesInput):
    source: PaperSourceKind


def _clean_secret(value: SecretStr | None, *, label: str) -> SecretStr | None:
    if value is None:
        return None
    raw = value.get_secret_value().strip()
    if not raw:
        return None
    if not all(33 <= ord(ch) <= 126 for ch in raw):
        raise HTTPException(422, f"{label} 仅支持 ASCII 可见字符，请检查是否误粘贴了空格或换行。")
    return SecretStr(raw)


def _clean_mailto(value: str) -> str:
    raw = value.strip()
    if not raw:
        return ""
    if not raw.isascii() or len(raw) > 254 or not _EMAIL_RE.fullmatch(raw):
        raise HTTPException(
            422, "请填写有效的邮箱地址（例如 researcher@university.edu），留空则使用默认公共池。"
        )
    return raw


def public_settings(settings: Settings) -> dict[str, object]:
    return {
        field: getattr(settings, field)
        for fields in FIELDS.values()
        for field in fields
        if field not in SECRETS
    } | {
        "openai_key_set": bool(settings.openai_api_key.get_secret_value().strip()),
        "zotero_key_set": bool(settings.zotero_api_key.get_secret_value().strip()),
        "zotero_webdav_password_set": bool(
            settings.zotero_webdav_password.get_secret_value().strip()
        ),
        "semantic_scholar_key_set": bool(
            settings.semantic_scholar_api_key.get_secret_value().strip()
        ),
        "openalex_key_set": bool(settings.openalex_api_key.get_secret_value().strip()),
        "pubmed_key_set": bool(settings.pubmed_api_key.get_secret_value().strip()),
        "zotero_local_base_url": settings.zotero_local_base_url,
        "desktop_ollama_url": os.environ.get("PERSONARADAR_MODEL_HOST")
        if settings.desktop_managed
        else None,
    }


def paper_sources_candidate(settings: Settings, data: PaperSourcesInput) -> Settings:
    updates: dict[str, object] = {}
    key_specs = (
        (
            "semantic_scholar_api_key",
            "clear_semantic_scholar_api_key",
            "Semantic Scholar API Key",
        ),
        ("openalex_api_key", "clear_openalex_api_key", "OpenAlex API Key"),
        ("pubmed_api_key", "clear_pubmed_api_key", "PubMed (NCBI) API Key"),
    )
    for field_name, clear_name, label in key_specs:
        cleaned = _clean_secret(getattr(data, field_name), label=label)
        clear_requested = bool(getattr(data, clear_name))
        if clear_requested and cleaned is not None:
            raise HTTPException(422, f"{label} 不能同时填写新密钥与清除密钥。")
        if clear_requested:
            updates[field_name] = SecretStr("")
        elif cleaned is not None:
            updates[field_name] = cleaned
        else:
            existing = getattr(settings, field_name).get_secret_value().strip()
            updates[field_name] = SecretStr(existing)
    if data.crossref_mailto is not None:
        updates["crossref_mailto"] = _clean_mailto(data.crossref_mailto)
    return settings.model_copy(update=updates)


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
    cleaned_key = _clean_secret(data.api_key, label="模型 API Key")
    key = cleaned_key or (
        SecretStr(existing)
        if (existing := settings.openai_api_key.get_secret_value().strip())
        else None
    )
    if (url != settings.openai_base_url.rstrip("/") and cleaned_key is None) or key is None:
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
        raise HTTPException(404, "模型安装仅在桌面版开放")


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
    from app.services.zotero_client import ZoteroClientError
    from app.services.zotero_env import clear_diagnostics_cache
    from app.services.zotero_export import clear_collections_cache
    from app.services.zotero_webdav import normalize_webdav_base_url

    updates: dict[str, object] = {"zotero_mode": data.mode}
    if data.mode == "web":
        if not data.library_id.isascii() or not data.library_id.isdecimal():
            raise HTTPException(422, "请填写数字形式的 Zotero 个人库 ID。")
        cleaned_key = _clean_secret(data.api_key, label="Zotero Web API Key")
        key = cleaned_key or (
            SecretStr(existing)
            if (existing := settings.zotero_api_key.get_secret_value().strip())
            else None
        )
        if key is None or (data.library_id != settings.zotero_library_id and cleaned_key is None):
            raise HTTPException(422, "请为此个人库输入 Zotero Web API Key。")
        updates.update(zotero_api_key=key, zotero_library_id=data.library_id)

    strategy = data.web_pdf_strategy or settings.zotero_web_pdf_strategy
    updates["zotero_web_pdf_strategy"] = strategy
    next_url = settings.zotero_webdav_url if data.webdav_url is None else data.webdav_url.strip()
    next_user = (
        settings.zotero_webdav_username
        if data.webdav_username is None
        else data.webdav_username.strip()
    )
    cleaned_dav_pwd = _clean_secret(data.webdav_password, label="WebDAV 密码")
    if data.clear_webdav_password and cleaned_dav_pwd is not None:
        raise HTTPException(422, "WebDAV 密码不能同时填写新密码与清除密码。")
    if data.clear_webdav_password:
        next_pwd = SecretStr("")
    elif cleaned_dav_pwd is not None:
        next_pwd = cleaned_dav_pwd
    else:
        next_pwd = SecretStr(settings.zotero_webdav_password.get_secret_value().strip())

    if data.mode == "web" and strategy == "webdav":
        try:
            normalized_url = normalize_webdav_base_url(next_url)
        except ZoteroClientError as exc:
            raise HTTPException(422, exc.message) from exc
        if not next_user:
            raise HTTPException(422, "使用 WebDAV 直传时，请填写 WebDAV 用户名。")
        prev_norm = ""
        if settings.zotero_webdav_url.strip():
            try:
                prev_norm = normalize_webdav_base_url(settings.zotero_webdav_url)
            except ZoteroClientError:
                prev_norm = settings.zotero_webdav_url.strip()
        if not next_pwd.get_secret_value() or (
            prev_norm and normalized_url != prev_norm and cleaned_dav_pwd is None
        ):
            raise HTTPException(422, "请为此 WebDAV 地址输入密码或应用专用密码。")
        next_url = normalized_url
    elif next_url:
        try:
            next_url = normalize_webdav_base_url(next_url)
        except ZoteroClientError as exc:
            raise HTTPException(422, exc.message) from exc

    updates.update(
        zotero_webdav_url=next_url,
        zotero_webdav_username=next_user,
        zotero_webdav_password=next_pwd,
    )
    result = persist("zotero", settings.model_copy(update=updates))
    clear_collections_cache()
    clear_diagnostics_cache()
    return result


@router.post("/zotero/webdav/test")
def test_zotero_webdav(data: ZoteroWebDAVTestInput, settings: Config) -> dict[str, str]:
    from app.services.zotero_client import ZoteroClientError
    from app.services.zotero_webdav import ZoteroWebDAVClient, normalize_webdav_base_url

    next_url = settings.zotero_webdav_url if data.webdav_url is None else data.webdav_url.strip()
    next_user = (
        settings.zotero_webdav_username
        if data.webdav_username is None
        else data.webdav_username.strip()
    )
    cleaned_pwd = _clean_secret(data.webdav_password, label="WebDAV 密码")
    next_pwd = cleaned_pwd or SecretStr(settings.zotero_webdav_password.get_secret_value().strip())
    try:
        normalized_url = normalize_webdav_base_url(next_url)
    except ZoteroClientError as exc:
        raise HTTPException(422, exc.message) from exc
    if not next_user:
        raise HTTPException(422, "使用 WebDAV 直传时，请填写 WebDAV 用户名。")
    prev_norm = ""
    if settings.zotero_webdav_url.strip():
        try:
            prev_norm = normalize_webdav_base_url(settings.zotero_webdav_url)
        except ZoteroClientError:
            prev_norm = settings.zotero_webdav_url.strip()
    if not next_pwd.get_secret_value() or (
        normalized_url != prev_norm and cleaned_pwd is None
    ):
        raise HTTPException(422, "请为此 WebDAV 地址输入密码或应用专用密码。")
    candidate = settings.model_copy(
        update={
            "zotero_webdav_url": normalized_url,
            "zotero_webdav_username": next_user,
            "zotero_webdav_password": next_pwd,
        }
    )
    try:
        return ZoteroWebDAVClient(candidate).test_connection()
    except ZoteroClientError as exc:
        raise HTTPException(422, exc.message) from exc


@router.put("/paper-sources")
def save_paper_sources(data: PaperSourcesInput, settings: Config) -> dict[str, object]:
    return persist("paper_sources", paper_sources_candidate(settings, data))


def _probe_paper_source(source: PaperSourceKind, candidate: Settings) -> dict[str, str]:
    proxy = candidate.topic_search_proxy or None
    trust_env = proxy is None
    mailto = candidate.crossref_mailto.strip()
    polite_ua = f"ResearchRadar/1.0 (mailto:{mailto})" if mailto else "ResearchRadar/1.0"
    try:
        with httpx.Client(
            proxy=proxy,
            trust_env=trust_env,
            timeout=10.0,
            follow_redirects=False,
        ) as client:
            if source == "semantic_scholar":
                key = candidate.semantic_scholar_api_key.get_secret_value().strip()
                headers = {"x-api-key": key} if key else {}
                response = client.get(
                    "https://api.semanticscholar.org/graph/v1/paper/ARXIV:1706.03762",
                    params={"fields": "title"},
                    headers=headers,
                )
                if response.status_code == 200:
                    payload = response.json()
                    if not isinstance(payload, dict) or not payload.get("paperId"):
                        raise HTTPException(422, "Semantic Scholar 返回格式异常，请稍后重试。")
                    return {
                        "mode": "keyed" if key else "anonymous",
                        "detail": (
                            "已连接 Semantic Scholar（已使用 API Key）"
                            if key
                            else "已连接 Semantic Scholar（当前为公开匿名额度）"
                        ),
                    }
                if response.status_code in (401, 403):
                    code = response.status_code
                    raise HTTPException(
                        422,
                        (
                            f"Semantic Scholar API Key 无效或无权限（HTTP {code}），"
                            "请核对密钥或清除后改用公开额度。"
                            if key
                            else f"Semantic Scholar 公开访问受限（HTTP {code}），"
                            "建议配置个人 API Key。"
                        ),
                    )
                if response.status_code == 429:
                    raise HTTPException(
                        422,
                        (
                            "Semantic Scholar 当前触发限流（HTTP 429），请稍后重试。"
                            if key
                            else "Semantic Scholar 公开共享额度触发限流（HTTP 429），"
                            "配置个人 API Key 可显著改善。"
                        ),
                    )
                raise HTTPException(
                    422, f"Semantic Scholar 返回 HTTP {response.status_code}，请稍后重试。"
                )

            if source == "openalex":
                key = candidate.openalex_api_key.get_secret_value().strip()
                headers = {
                    "User-Agent": polite_ua,
                    **({"Authorization": f"Bearer {key}"} if key else {}),
                }
                response = client.get(
                    "https://api.openalex.org/works",
                    params={"per-page": 1},
                    headers=headers,
                )
                if response.status_code == 200:
                    payload = response.json()
                    if not isinstance(payload, dict) or "results" not in payload:
                        raise HTTPException(422, "OpenAlex 返回格式异常，请稍后重试。")
                    return {
                        "mode": "keyed" if key else "anonymous",
                        "detail": (
                            "已连接 OpenAlex（已使用 API Key，支持多页分页）"
                            if key
                            else "已连接 OpenAlex（当前为公开匿名模式，仅首屏）"
                        ),
                    }
                if response.status_code in (401, 403):
                    raise HTTPException(
                        422,
                        (
                            f"OpenAlex API Key 无效或未激活（HTTP {response.status_code}），"
                            "请检查密钥或清除后改用公开模式。"
                            if key
                            else f"OpenAlex 访问受限（HTTP {response.status_code}）。"
                        ),
                    )
                if response.status_code == 429:
                    raise HTTPException(422, "OpenAlex 当前触发速率或每日额度限制（HTTP 429）。")
                raise HTTPException(
                    422, f"OpenAlex 返回 HTTP {response.status_code}，请稍后重试。"
                )

            if source == "pubmed":
                key = candidate.pubmed_api_key.get_secret_value().strip()
                params: dict[str, str | int] = {
                    "db": "pubmed",
                    "term": "transformer",
                    "retmax": 1,
                    "retmode": "json",
                    "tool": "PersonaRadar",
                }
                if mailto:
                    params["email"] = mailto
                if key:
                    params["api_key"] = key
                response = client.get(
                    "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
                    params=params,
                )
                body_text = response.text or ""
                if response.status_code == 400 and key and "api key" in body_text.casefold():
                    raise HTTPException(
                        422,
                        "PubMed (NCBI) API Key 无效（HTTP 400），请核对密钥或清除后使用公开额度。",
                    )
                if response.status_code in (401, 403):
                    raise HTTPException(
                        422,
                        (
                            f"PubMed (NCBI) API Key 无效或受限（HTTP {response.status_code}），"
                            "请核对密钥或清除后使用公开额度。"
                            if key
                            else f"PubMed 访问受限（HTTP {response.status_code}）。"
                        ),
                    )
                if response.status_code == 429:
                    raise HTTPException(
                        422,
                        (
                            "PubMed (NCBI) 当前触发限流（HTTP 429），请稍后重试。"
                            if key
                            else "PubMed 公开额度触发限流（HTTP 429，限速 3 次/秒），"
                            "配置 NCBI API Key 可提升至 10 次/秒。"
                        ),
                    )
                if response.status_code != 200:
                    raise HTTPException(
                        422, f"PubMed 返回 HTTP {response.status_code}，请稍后重试。"
                    )
                payload = response.json()
                if not isinstance(payload, dict):
                    raise HTTPException(422, "PubMed 返回格式异常，请稍后重试。")
                top_error = str(payload.get("error") or payload.get("ERROR") or "")
                if top_error and "api key" in top_error.casefold():
                    raise HTTPException(
                        422,
                        "PubMed (NCBI) API Key 无效，请核对密钥或清除后使用公开额度。",
                    )
                if not isinstance(payload.get("esearchresult"), dict):
                    raise HTTPException(422, "PubMed 返回缺少检索结果，请稍后重试。")
                return {
                    "mode": "keyed" if key else "anonymous",
                    "detail": (
                        "已连接 PubMed（已使用 NCBI API Key，限速 10 次/秒）"
                        if key
                        else "已连接 PubMed（当前为公开额度，限速 3 次/秒）"
                    ),
                }

            # crossref
            response = client.get(
                "https://api.crossref.org/works",
                params={"rows": 1, "select": "DOI,title"},
                headers={"User-Agent": polite_ua},
            )
            if response.status_code == 200:
                payload = response.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("message"), dict):
                    raise HTTPException(422, "Crossref 返回格式异常，请稍后重试。")
                return {
                    "mode": "polite" if mailto else "public",
                    "detail": (
                        f"已连接 Crossref（已启用礼貌池 mailto: {mailto}）"
                        if mailto
                        else "已连接 Crossref（未填写邮箱，使用默认公共池）"
                    ),
                }
            if response.status_code == 429:
                raise HTTPException(
                    422, "Crossref 当前触发限流（HTTP 429），建议填写礼貌邮箱后重试。"
                )
            raise HTTPException(
                422, f"Crossref 返回 HTTP {response.status_code}，请稍后重试。"
            )
    except HTTPException:
        raise
    except httpx.TimeoutException as exc:
        raise HTTPException(422, "连接超时，请检查网络连接或系统代理。") from exc
    except (httpx.RequestError, ValueError, TypeError) as exc:
        raise HTTPException(422, "无法连接该论文来源，请检查网络连接或系统代理。") from exc


@router.post("/paper-sources/test")
def test_paper_source(data: PaperSourceTestInput, settings: Config) -> dict[str, str]:
    candidate = paper_sources_candidate(settings, data)
    return _probe_paper_source(data.source, candidate)
