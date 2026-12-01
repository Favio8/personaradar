"""Schemas for bounded event/fact pair classification."""

from pydantic import BaseModel, ConfigDict, Field


class ContentPairJudgement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    relation: str = Field(pattern="^(same_fact|development|different|uncertain)$")
    confidence: float = Field(ge=0, le=1, strict=True)
    left_evidence: str = Field(default="", max_length=200)
    right_evidence: str = Field(default="", max_length=200)


class ContentPairBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pairs: list[ContentPairJudgement]
