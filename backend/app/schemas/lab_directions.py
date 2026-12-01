"""Pydantic contracts for lab-wide directions and shared materials."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

DirectionStatus = Literal["pending", "active", "rejected", "withdrawn", "archived"]
MaterialKind = Literal["paper", "blog", "news", "report", "other"]
MaterialSource = Literal["manual", "url", "library"]


def _clean_tags(value: object) -> object:
    if not isinstance(value, list):
        return value
    cleaned: list[str] = []
    for item in value:
        text = str(item).strip() if item is not None else ""
        if text and text not in cleaned:
            cleaned.append(text[:20])
    return cleaned[:5]


class LabDirectionCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(min_length=20, max_length=2000)
    owner_account_id: int | None = Field(default=None, gt=0)


class LabDirectionSubmit(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(min_length=20, max_length=2000)


class LabDirectionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = Field(default=None, min_length=20, max_length=2000)
    owner_account_id: int | None = Field(default=None, gt=0)


class LabDirectionApprove(BaseModel):
    owner_account_id: int = Field(gt=0)
    note: str = Field(default="", max_length=500)


class LabDirectionReject(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class LabDirectionDelete(BaseModel):
    confirmation: str = Field(min_length=1, max_length=160)


class LabMaterialCreate(BaseModel):
    entry_point: str = Field(default="library", max_length=32)
    source_kind: MaterialSource
    kind: MaterialKind | None = None
    title: str | None = Field(default=None, min_length=1, max_length=1000)
    authors: list[str] = Field(default_factory=list, max_length=50)
    year: int | None = Field(default=None, ge=1900, le=2100)
    venue: str | None = Field(default=None, max_length=255)
    doi: str | None = Field(default=None, max_length=128)
    arxiv_id: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=2000)
    abstract: str | None = Field(default=None, max_length=20000)
    excerpt: str | None = Field(default=None, max_length=6000)
    summary_zh: str | None = Field(default=None, max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=5)
    paper_ids: list[int] = Field(default_factory=list, max_length=20)

    @field_validator("tags", mode="before")
    @classmethod
    def _clean_tag_list(cls, value: object) -> object:
        return _clean_tags(value)

    @field_validator("authors", mode="before")
    @classmethod
    def _clean_authors(cls, value: object) -> object:
        if not isinstance(value, list):
            return value
        cleaned: list[str] = []
        for item in value:
            text = str(item).strip() if item is not None else ""
            if text and text not in cleaned:
                cleaned.append(text[:160])
        return cleaned[:50]

    @model_validator(mode="after")
    def _validate_source(self) -> LabMaterialCreate:
        if self.source_kind == "manual" and not (self.title or "").strip():
            raise ValueError("手动录入必须填写标题")
        if self.source_kind == "url" and not (self.url or "").strip():
            raise ValueError("链接入库必须填写 URL")
        if self.source_kind == "library":
            if not self.paper_ids:
                raise ValueError("请至少选择一篇论文")
            if len(self.paper_ids) > 20:
                raise ValueError("单次最多导入 20 篇论文")
        return self


class LabMaterialPatch(BaseModel):
    kind: MaterialKind | None = None
    title: str | None = Field(default=None, min_length=1, max_length=1000)
    authors: list[str] | None = Field(default=None, max_length=50)
    year: int | None = Field(default=None, ge=1900, le=2100)
    venue: str | None = Field(default=None, max_length=255)
    doi: str | None = Field(default=None, max_length=128)
    arxiv_id: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=2000)
    abstract: str | None = Field(default=None, max_length=20000)
    excerpt: str | None = Field(default=None, max_length=6000)
    summary_zh: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = Field(default=None, max_length=5)

    @field_validator("tags", mode="before")
    @classmethod
    def _clean_tag_list(cls, value: object) -> object:
        return _clean_tags(value)

    @field_validator("authors", mode="before")
    @classmethod
    def _clean_authors(cls, value: object) -> object:
        if not isinstance(value, list):
            return value
        cleaned: list[str] = []
        for item in value:
            text = str(item).strip() if item is not None else ""
            if text and text not in cleaned:
                cleaned.append(text[:160])
        return cleaned[:50]


class LabMaterialAiResult(BaseModel):
    """Model output; every field is optional except a usable summary."""

    summary_zh: str = Field(min_length=1, max_length=120)
    tags: list[str] = Field(default_factory=list, min_length=3, max_length=5)
    kind: MaterialKind | None = None
    title: str | None = Field(default=None, max_length=500)
    authors: list[str] = Field(default_factory=list, max_length=20)
    year: int | None = Field(default=None, ge=1900, le=2100)
    doi: str | None = Field(default=None, max_length=128)

    @field_validator("kind", mode="before")
    @classmethod
    def _normalize_kind(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().casefold()
            if normalized in {"paper", "blog", "news", "report", "other"}:
                return normalized
        return None

    @field_validator("tags", mode="before")
    @classmethod
    def _clean_tag_list(cls, value: object) -> object:
        return _clean_tags(value)

    @field_validator("authors", mode="before")
    @classmethod
    def _clean_authors(cls, value: object) -> object:
        if not isinstance(value, list):
            return value
        cleaned: list[str] = []
        for item in value:
            text = str(item).strip() if item is not None else ""
            if text and text not in cleaned:
                cleaned.append(text[:160])
        return cleaned[:20]
