"""Built-in direction-group DNA templates and config normalization."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.schemas.llm import ARXIV_CATEGORY_WHITELIST

_MAX_KEYWORDS = 12
_MAX_CATEGORIES = 12
_MAX_TRACKS = 8

# template_id -> static config (without requiring template_id inside until apply)
_TEMPLATES: dict[str, dict[str, Any]] = {
    "event-imaging": {
        "label": "事件相机 / 计算成像",
        "description": "Event camera, computational imaging, IQA, enhancement",
        "keywords": [
            "event camera",
            "event-based vision",
            "neuromorphic",
            "computational imaging",
            "image quality assessment",
            "image enhancement",
        ],
        "arxiv_categories": ["cs.CV", "eess.IV", "cs.AI", "cs.RO"],
        "sources": {"semantic_scholar": True, "pubmed": False},
        "tracks": ["event", "imaging"],
    },
    "multimodal-llm": {
        "label": "多模态大模型",
        "description": "MLLM / VLM / agent / vision-language",
        "keywords": [
            "multimodal large language model",
            "vision-language model",
            "MLLM",
            "VLM",
            "vision language agent",
            "embodied AI",
        ],
        "arxiv_categories": ["cs.AI", "cs.CL", "cs.CV", "cs.LG", "cs.RO"],
        "sources": {"semantic_scholar": True, "pubmed": False},
        "tracks": ["llm", "multimodal"],
    },
    "general-ai": {
        "label": "通用 AI / CV",
        "description": "Broad AI and computer vision defaults",
        "keywords": [
            "computer vision",
            "deep learning",
            "machine learning",
            "neural network",
        ],
        "arxiv_categories": ["cs.AI", "cs.CV", "cs.LG", "cs.CL", "cs.RO", "stat.ML"],
        "sources": {"semantic_scholar": True, "pubmed": False},
        "tracks": ["general"],
    },
}


def list_templates() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for template_id, body in _TEMPLATES.items():
        items.append(
            {
                "template_id": template_id,
                "label": body["label"],
                "description": body["description"],
                "keywords": list(body["keywords"]),
                "arxiv_categories": list(body["arxiv_categories"]),
                "sources": dict(body["sources"]),
                "tracks": list(body["tracks"]),
            }
        )
    return items


def get_template(template_id: str) -> dict[str, Any] | None:
    body = _TEMPLATES.get(template_id.strip())
    if body is None:
        return None
    return {
        "template_id": template_id.strip(),
        "label": body["label"],
        "description": body["description"],
        "keywords": list(body["keywords"]),
        "arxiv_categories": list(body["arxiv_categories"]),
        "sources": dict(body["sources"]),
        "tracks": list(body["tracks"]),
    }


def apply_template(template_id: str) -> dict[str, Any]:
    """Return a direction_config dict ready to store on FeishuChat."""
    template = get_template(template_id)
    if template is None:
        raise ValueError(f"Unknown direction template: {template_id}")
    return normalize_direction_config(
        {
            "template_id": template["template_id"],
            "keywords": template["keywords"],
            "arxiv_categories": template["arxiv_categories"],
            "sources": template["sources"],
            "tracks": template["tracks"],
        }
    )


def _string_list(value: object, *, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = str(item).strip()
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def normalize_direction_config(raw: object) -> dict[str, Any]:
    """Coerce arbitrary JSON into a safe direction_config dict."""
    data = raw if isinstance(raw, dict) else {}
    template_id = str(data.get("template_id") or "").strip() or None
    keywords = _string_list(data.get("keywords"), limit=_MAX_KEYWORDS)
    categories_raw = _string_list(data.get("arxiv_categories"), limit=_MAX_CATEGORIES)
    arxiv_categories = [c for c in categories_raw if c in ARXIV_CATEGORY_WHITELIST]
    sources_raw = data.get("sources")
    sources_in = sources_raw if isinstance(sources_raw, dict) else {}
    sources: dict[str, bool] = {}
    if "semantic_scholar" in sources_in:
        sources["semantic_scholar"] = bool(sources_in["semantic_scholar"])
    if "pubmed" in sources_in:
        sources["pubmed"] = bool(sources_in["pubmed"])
    tracks = _string_list(data.get("tracks"), limit=_MAX_TRACKS)
    result: dict[str, Any] = {
        "keywords": keywords,
        "arxiv_categories": arxiv_categories,
        "sources": sources,
        "tracks": tracks,
    }
    if template_id:
        result["template_id"] = template_id
    return result


def categories_from_config(config: object) -> list[str]:
    normalized = normalize_direction_config(config)
    return list(normalized.get("arxiv_categories") or [])


def keywords_from_config(config: object) -> list[str]:
    normalized = normalize_direction_config(config)
    return list(normalized.get("keywords") or [])


def source_flag(config: object, name: str) -> bool | None:
    """Return True/False if explicitly set, else None (caller uses default logic)."""
    normalized = normalize_direction_config(config)
    sources = normalized.get("sources")
    if not isinstance(sources, dict) or name not in sources:
        return None
    return bool(sources[name])


def empty_direction_config() -> dict[str, Any]:
    return deepcopy(
        {"keywords": [], "arxiv_categories": [], "sources": {}, "tracks": []}
    )
