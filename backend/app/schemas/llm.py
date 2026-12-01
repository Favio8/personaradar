from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def _as_text(value: Any) -> Any:
    """Join a list into text so array output for a free-text field still validates."""
    if isinstance(value, list):
        return "\n".join(str(item) for item in value)
    return value


def _as_list(value: Any) -> Any:
    """Wrap a scalar string into a list so it still validates for a list field."""
    if isinstance(value, str):
        return [value] if value.strip() else []
    return value


ARXIV_CATEGORY_WHITELIST = frozenset(
    {
        "cs.AI",
        "cs.CL",
        "cs.CV",
        "cs.HC",
        "cs.IR",
        "cs.LG",
        "cs.RO",
        "eess.IV",
        "eess.SP",
        "q-bio.NC",
        "q-bio.QM",
        "stat.ML",
    }
)


class DirectionContext(BaseModel):
    """Confirmed direction snapshot passed to recall/screening/matching."""

    direction_id: int
    version_id: int
    version_no: int
    relation_type: str = "focus"
    name: str = ""
    overview: str = ""
    core_questions: list[str] = Field(default_factory=list)
    methods: list[str] = Field(default_factory=list)
    tasks: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    boundaries: str = ""
    matching_summary: str = ""
    excluded_topics: list[str] = Field(default_factory=list)
    seed_titles: list[str] = Field(default_factory=list)


class LabDirectionContext(DirectionContext):
    membership_revision: int
    source_hash: str


class MemberContext(BaseModel):
    member_profile_id: int
    open_id: str
    research_direction: str
    keywords: list[str]
    directions: list[DirectionContext] = Field(default_factory=list)
    lab_directions: list[LabDirectionContext] = Field(default_factory=list)


class SearchTerms(BaseModel):
    terms: list[str] = Field(min_length=1, max_length=12)


class ArxivCategorySelection(BaseModel):
    categories: list[str] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def validate_categories(self) -> "ArxivCategorySelection":
        invalid = set(self.categories) - ARXIV_CATEGORY_WHITELIST
        if invalid:
            raise ValueError(f"Unsupported arXiv categories: {sorted(invalid)}")
        self.categories = list(dict.fromkeys(self.categories))
        return self


class MemberScreenScore(BaseModel):
    member_profile_id: int
    score: int = Field(ge=0, le=100)


class PaperRelevance(BaseModel):
    external_id: str = Field(min_length=1, max_length=32)
    score: int = Field(ge=0, le=100)
    reason: str = Field(default="", max_length=500)
    # Optional per-member scores for multi-direction groups. When present, global
    # `score` should be the max; when absent, callers fall back to group ranking.
    member_scores: list[MemberScreenScore] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def align_score_with_member_scores(self) -> "PaperRelevance":
        if self.member_scores:
            peak = max(item.score for item in self.member_scores)
            if peak > self.score:
                self.score = peak
        return self


class PaperScreening(BaseModel):
    papers: list[PaperRelevance] = Field(min_length=1, max_length=20)


class DirectionHit(BaseModel):
    direction_id: int
    direction_version_id: int | None = None
    score: int = Field(ge=0, le=100)
    reason: str = Field(default="", max_length=300)
    hit_concepts: list[str] = Field(default_factory=list, max_length=8)


class MatchAssessment(BaseModel):
    member_profile_id: int
    score: int = Field(ge=0, le=100)
    reason: str = Field(min_length=1, max_length=500)
    matched_keywords: list[str] = Field(default_factory=list, max_length=12)
    direction_hits: list[DirectionHit] = Field(default_factory=list, max_length=10)
    personal_score: int | None = Field(default=None, ge=0, le=100)
    personal_reason: str = Field(default="", max_length=500)
    lab_direction_hits: list[DirectionHit] = Field(default_factory=list, max_length=100)

    _coerce_reason = field_validator("reason", mode="before")(_as_text)
    _coerce_matched_keywords = field_validator("matched_keywords", mode="before")(_as_list)


class CommentAnalysis(BaseModel):
    topics: list[str] = Field(default_factory=list, max_length=10)
    sentiment: Literal["positive", "negative", "neutral"] = "neutral"

    _coerce_topics = field_validator("topics", mode="before")(_as_list)

    @field_validator("topics", mode="after")
    @classmethod
    def clean_topics(cls, value: list[str]) -> list[str]:
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        return list(dict.fromkeys(cleaned))[:10]


class NewsAnalysis(BaseModel):
    summary_zh: str = Field(min_length=1, max_length=2000)
    matches: list[MatchAssessment] = Field(default_factory=list)

    _coerce_summary = field_validator("summary_zh", mode="before")(_as_text)


class PaperAnalysis(BaseModel):
    summary_zh: str = Field(min_length=1, max_length=2000)
    contributions: list[str] = Field(default_factory=list, max_length=5)
    method: str = Field(default="", max_length=1000)
    limitations: str = Field(default="", max_length=1000)
    keywords: list[str] = Field(default_factory=list, max_length=12)
    matches: list[MatchAssessment] = Field(default_factory=list)

    _coerce_text = field_validator("summary_zh", "method", "limitations", mode="before")(_as_text)
    _coerce_lists = field_validator("contributions", "keywords", mode="before")(_as_list)
