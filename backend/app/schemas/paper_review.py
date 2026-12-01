from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DIMENSIONS = ("novelty", "method", "experiments", "limitations", "reproducibility")


class EvidenceQuote(BaseModel):
    locator: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=8, max_length=600)


class ReviewDimension(BaseModel):
    score: int | None = Field(default=None, ge=1, le=5)
    reason: str = Field(min_length=1, max_length=1000)
    confidence: Literal["high", "medium", "low"] = "low"
    evidence: list[EvidenceQuote] = Field(default_factory=list, max_length=20)
    gaps: list[str] = Field(default_factory=list, max_length=5)


class PaperAsset(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    kind: Literal["code", "training", "model", "dataset", "config", "environment", "project"]
    ownership: Literal["official", "third_party", "unknown"] = "unknown"
    purpose: str = Field(min_length=1, max_length=500)
    evidence: EvidenceQuote
    access_status: str = "pending"
    checked_at: str | None = None


class PaperReviewDraft(BaseModel):
    paper_type: Literal["method", "survey", "theory", "benchmark", "other"] = "other"
    dimensions: dict[str, ReviewDimension]
    strengths: list[str] = Field(default_factory=list, max_length=5)
    concerns: list[str] = Field(default_factory=list, max_length=5)
    severity: Literal["none", "minor", "major", "unknown"] = "unknown"
    reading_advice: str = Field(min_length=1, max_length=1000)
    assets: list[PaperAsset] = Field(default_factory=list, max_length=40)


class PaperChunkNotes(BaseModel):
    notes: str = Field(min_length=1, max_length=5000)
    evidence: list[EvidenceQuote] = Field(default_factory=list, max_length=20)
    assets: list[PaperAsset] = Field(default_factory=list, max_length=20)
