from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SourceKind = Literal["paper", "web", "news", "industry", "ai_news", "academic"]
ResearchMode = Literal["web", "academic", "hybrid"]


class AcademicDocumentInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    title: str = Field(min_length=1, max_length=500)
    authors: list[str] = Field(default_factory=list, max_length=30)
    year: int | None = Field(default=None, ge=1900, le=2100)
    venue: str | None = Field(default=None, max_length=300)
    doi: str | None = Field(default=None, max_length=200)
    abstract: str | None = Field(default=None, max_length=8000)
    url: str | None = Field(default=None, max_length=1000)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    doc_type: str | None = Field(default=None, max_length=30)
    source: str = Field(default="manual", max_length=30)


class AcademicConfig(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    keywords_zh: list[str] = Field(default_factory=list, max_length=20)
    keywords_en: list[str] = Field(default_factory=list, max_length=20)
    seed_dois: list[str] = Field(default_factory=list, max_length=10)
    import_job_id: str | None = Field(default=None, max_length=36)
    build_knowledge_base: bool = False
    year_from: int | None = Field(default=None, ge=1900, le=2100)
    year_to: int | None = Field(default=None, ge=1900, le=2100)
    max_documents: int = Field(default=40, ge=5, le=100)
    language: Literal["zh", "en", "zh_en"] = "zh_en"
    providers: list[Literal["open_metadata", "manual"]] = ["open_metadata", "manual"]
    imported_documents: list[AcademicDocumentInput] = Field(default_factory=list, max_length=1000)

    @model_validator(mode="after")
    def validate_range(self) -> "AcademicConfig":
        if (
            self.year_from is not None
            and self.year_to is not None
            and self.year_from > self.year_to
        ):
            raise ValueError("year_from 不能晚于 year_to")
        return self


class KbEntryDraft(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    category: Literal["concept", "method", "data", "comparison", "controversy", "reading"]
    question: str = Field(min_length=1, max_length=300)
    short_answer: str = Field(min_length=1, max_length=600)
    answer: str = Field(min_length=1, max_length=4000)
    source_ids: list[int] = Field(min_length=1, max_length=12)
    confidence: Literal["high", "medium", "low"] = "medium"


class KbDraft(BaseModel):
    entries: list[KbEntryDraft] = Field(default_factory=list, max_length=60)


class KbAsk(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    question: str = Field(min_length=1, max_length=500)
    resource_id: str | None = Field(default=None, max_length=36)


class TopicCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    topic: str = Field(min_length=1, max_length=200)
    instructions: str = Field(min_length=1, max_length=4000)
    source_types: list[SourceKind] = Field(default_factory=list, max_length=6)
    mode: ResearchMode = "web"
    academic: AcademicConfig | None = None

    @model_validator(mode="after")
    def validate_mode(self) -> "TopicCreate":
        if self.mode in {"academic", "hybrid"}:
            if self.academic is None:
                raise ValueError("学术综述需要提供 academic 配置")
            if not (
                any(item.strip() for item in self.academic.keywords_zh)
                or any(item.strip() for item in self.academic.keywords_en)
                or self.academic.imported_documents
                or self.academic.import_job_id
            ):
                raise ValueError("学术综述至少需要一个关键词或导入题录")
        if self.mode == "academic":
            self.source_types = ["academic"]
        elif self.mode == "hybrid":
            self.source_types = list(
                dict.fromkeys(["paper", "web", *[k for k in self.source_types if k != "academic"]])
            )
        elif not self.source_types:
            raise ValueError("至少选择一种资料类型")
        if "ai_news" in self.source_types and not (2 <= len(self.topic) <= 200):
            raise ValueError("近期 AI 资讯的主题长度需要在 2 到 200 个字符之间")
        return self


class TopicSend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_type: Literal["chat", "user"] = "user"
    target_ids: list[str] = Field(default_factory=list, max_length=50)


class DiscussionCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    kind: Literal["comment", "question"] = "comment"
    content: str = Field(min_length=1, max_length=2000)
    parent_id: str | None = None


class TopicPlan(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=4)
    research_questions: list[str] = Field(default_factory=list, max_length=8)
    required_formats: list[Literal["comparison_table", "timeline_table"]] = Field(
        default_factory=list, max_length=2
    )
    followup_queries: list[str] = Field(default_factory=list, max_length=4)


class TopicSection(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=6000)
    source_ids: list[int] = Field(min_length=1, max_length=24)


class TopicReportBody(BaseModel):
    summary: str = Field(min_length=1, max_length=2500)
    sections: list[TopicSection] = Field(min_length=1, max_length=10)


class TopicAnswer(BaseModel):
    answer: str = Field(min_length=1, max_length=6000)
    source_ids: list[int] = Field(default_factory=list, max_length=24)


class TopicSourceScore(BaseModel):
    model_config = ConfigDict(extra="ignore")
    candidate_key: str
    score: int = Field(ge=0, le=100, strict=True)
    concept_match: bool = Field(strict=True)
    sufficient_evidence: bool = Field(strict=True)
    reason: str = Field(default="", max_length=200)
    support_role: Literal["core", "background", "case_study"] = "background"


class TopicReviewIssue(BaseModel):
    code: str = Field(max_length=80)
    severity: Literal["error", "warning"]
    excerpt: str = Field(default="", max_length=700)
    reason: str = Field(min_length=1, max_length=900)
    source_ids: list[int] = Field(default_factory=list, max_length=24)


class TopicReportReview(BaseModel):
    issues: list[TopicReviewIssue] = Field(max_length=12)
    missing_requirements: list[str] = Field(max_length=8)


class TopicSourceScoreBatch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    scores: list[TopicSourceScore]
