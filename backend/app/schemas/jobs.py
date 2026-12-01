from typing import Literal

from pydantic import BaseModel, Field


class DailyDigestRequest(BaseModel):
    chat_id: str | None = None


class SearchPapersRequest(BaseModel):
    query: str = Field(min_length=2, max_length=300)
    chat_id: str | None = None
    max_results: int = Field(default=10, ge=1, le=30)


class JobAccepted(BaseModel):
    job_id: str
    task_id: str
    status: Literal["pending"] = "pending"


class JobStatusResponse(BaseModel):
    job_id: str
    kind: str
    status: str
    chat_id: str | None
    progress: int
    result: dict[str, object]
    error: str | None
