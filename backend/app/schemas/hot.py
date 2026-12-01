from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

HotCategory = Literal["all", "ai-models", "ai-products", "industry", "paper", "tip", "other"]


class HotPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot_id: str
    event_ids: list[str] = Field(min_length=1, max_length=5)
    targets: list[dict[str, str]] = Field(min_length=1, max_length=10)

    @field_validator("targets")
    @classmethod
    def validate_targets(cls, targets: list[dict[str, str]]) -> list[dict[str, str]]:
        for target in targets:
            if (
                set(target) != {"target_type", "target_id"}
                or target["target_type"] not in {"chat", "user"}
                or not 1 <= len(target["target_id"]) <= 128
            ):
                raise ValueError("请选择有效的群或成员")
        return targets


class HotDeliverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_token: str
    client_request_id: str

    @field_validator("preview_token", "client_request_id")
    @classmethod
    def validate_uuid(cls, value: str) -> str:
        return str(UUID(value))
