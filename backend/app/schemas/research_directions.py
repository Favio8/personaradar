"""Pydantic contracts for the research-direction feature (PRD 3.9, 5.4)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

RelationType = Literal["primary", "focus"]
InputKind = Literal["title", "doi", "arxiv", "url", "pdf_upload", "pdf_url"]
SourceMarker = Literal[
    "user_description",
    "paper_metadata",
    "paper_abstract",
    "fulltext_excerpt",
    "user_edit",
    "insufficient",
]


class FieldBasis(BaseModel):
    """Where one structured field came from (PRD 5.5)."""

    source: SourceMarker = "insufficient"
    ref_ids: list[int] = Field(default_factory=list, max_length=10)
    note: str = Field(default="", max_length=300)


class PaperCitation(BaseModel):
    ref_id: int = Field(gt=0)
    title: str = Field(default="", max_length=500)


class StructuredDirection(BaseModel):
    """The normalized direction description; every field may be empty.

    Empty means "insufficient material", never a prompt to invent content
    (PRD 3.4 / 5.4).  The AI candidate and manual edits share this shape.
    """

    normalized_name: str = Field(default="", max_length=120)
    normalized_name_en: str = Field(default="", max_length=160)
    overview: str = Field(default="", max_length=600)
    core_questions: list[str] = Field(default_factory=list, max_length=5)
    methods: list[str] = Field(default_factory=list, max_length=8)
    tasks: list[str] = Field(default_factory=list, max_length=8)
    research_objects: list[str] = Field(default_factory=list, max_length=8)
    keywords_zh: list[str] = Field(default_factory=list, max_length=12)
    keywords_en: list[str] = Field(default_factory=list, max_length=12)
    boundaries: str = Field(default="", max_length=600)
    representative_papers: list[PaperCitation] = Field(default_factory=list, max_length=5)
    matching_summary: str = Field(default="", max_length=600)
    pending_items: list[str] = Field(default_factory=list, max_length=10)
    conflicts: list[str] = Field(default_factory=list, max_length=10)
    field_basis: dict[str, FieldBasis] = Field(default_factory=dict)

    @field_validator(
        "core_questions",
        "methods",
        "tasks",
        "research_objects",
        "keywords_zh",
        "keywords_en",
        "pending_items",
        "conflicts",
        mode="before",
    )
    @classmethod
    def _clean_list(cls, value: object) -> object:
        if not isinstance(value, list):
            return value
        cleaned: list[str] = []
        for item in value:
            text = str(item).strip() if item is not None else ""
            if text and text not in cleaned:
                cleaned.append(text[:200])
        return cleaned


class DirectionCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=5000)
    relation_type: RelationType = "focus"
    excluded_topics: list[str] = Field(default_factory=list, max_length=100)


class DirectionPatchRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    name: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=5000)
    relation_type: RelationType | None = None
    excluded_topics: list[str] | None = Field(default=None, max_length=100)
    structured: StructuredDirection | None = None
    removed_ref_ids: list[int] = Field(default_factory=list, max_length=20)
    acknowledge_conflicts: bool = False


class DirectionPaperCreateRequest(BaseModel):
    reference_role: Literal["representative", "background"] = "representative"
    expected_revision: int = Field(ge=1)
    input_kind: InputKind
    value: str = Field(min_length=1, max_length=4000)


class DirectionPaperVerifyRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    ref_id: int = Field(gt=0)
    paper_id: int | None = Field(default=None, gt=0)
    candidate_index: int | None = Field(default=None, ge=0, le=4)
    verified: bool = True


class DirectionGenerateRequest(BaseModel):
    expected_revision: int = Field(ge=1)


class DirectionPaperEditRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    value: str | None = Field(default=None, max_length=4000)
    title: str | None = Field(default=None, max_length=1000)
    abstract: str | None = Field(default=None, max_length=4000)


class DirectionConfirmRequest(BaseModel):
    expected_revision: int = Field(ge=1)
    acknowledge_conflicts: bool = False


class DirectionTaskResponse(BaseModel):
    task_id: str
    direction_id: int
    status: str
    phase: str
    error_code: str | None = None
    error_message: str | None = None
    result_revision: int | None = None
    updated_at: datetime | None = None
