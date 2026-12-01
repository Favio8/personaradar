from datetime import datetime, time
from typing import Literal

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=256)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=8, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class AdminSessionResponse(BaseModel):
    username: str
    csrf_token: str
    expires_at: datetime


class AdminMeResponse(BaseModel):
    username: str
    last_login_at: datetime | None


class DeleteConfirmation(BaseModel):
    confirmation: str = Field(min_length=1, max_length=255)


class BulkCleanupRequest(BaseModel):
    before: datetime


class RetryJobRequest(BaseModel):
    confirmation: bool = True


class CancelJobRequest(BaseModel):
    force: bool = False


class ChatCreate(BaseModel):
    chat_id: str = Field(min_length=3, max_length=128)
    chat_name: str | None = Field(default=None, max_length=255)
    tenant_key: str | None = Field(default=None, max_length=128)
    enabled: bool = True
    timezone: str = Field(default="Asia/Shanghai", max_length=64)
    push_time: time = time(hour=14)
    news_enabled: bool = True
    news_push_time: time = time(hour=10)
    push_config: dict[str, object] | None = None
    direction_config: dict[str, object] | None = None


class ChatUpdate(BaseModel):
    chat_name: str | None = Field(default=None, max_length=255)
    tenant_key: str | None = Field(default=None, max_length=128)
    enabled: bool | None = None
    timezone: str | None = Field(default=None, max_length=64)
    push_time: time | None = None
    news_enabled: bool | None = None
    news_push_time: time | None = None
    push_config: dict[str, object] | None = None
    direction_config: dict[str, object] | None = None


class ApplyDirectionTemplateRequest(BaseModel):
    template_id: str = Field(min_length=1, max_length=64)


class MemberCreate(BaseModel):
    chat_id: str = Field(min_length=3, max_length=128)
    open_id: str = Field(min_length=3, max_length=128)
    user_id: str | None = Field(default=None, max_length=128)
    name: str | None = Field(default=None, max_length=255)
    research_direction: str = Field(default="", max_length=4000)
    keywords: list[str] = Field(default_factory=list, max_length=100)
    negative_keywords: list[str] = Field(default_factory=list, max_length=100)
    enabled: bool = True


class MemberUpdate(BaseModel):
    user_id: str | None = Field(default=None, max_length=128)
    name: str | None = Field(default=None, max_length=255)
    research_direction: str | None = Field(default=None, max_length=4000)
    keywords: list[str] | None = Field(default=None, max_length=100)
    negative_keywords: list[str] | None = Field(default=None, max_length=100)
    enabled: bool | None = None


class PaperCreate(BaseModel):
    source: str = Field(default="manual", min_length=2, max_length=32)
    external_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=2, max_length=2000)
    abstract: str = Field(min_length=2, max_length=30000)
    authors: list[str] = Field(default_factory=list, max_length=200)
    url: str = Field(min_length=1, max_length=4000)
    pdf_url: str | None = Field(default=None, max_length=4000)
    doi: str | None = Field(default=None, max_length=128)
    categories: list[str] = Field(default_factory=list, max_length=100)
    published_at: datetime


class MemberAccountCreate(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=256)
    open_id: str = Field(min_length=3, max_length=128)
    display_name: str | None = Field(default=None, max_length=255)


class MemberAccountBulkCreate(BaseModel):
    items: list[MemberAccountCreate] = Field(min_length=1, max_length=100)


class MemberAccountUpdate(BaseModel):
    username: str | None = Field(default=None, min_length=1, max_length=128)
    open_id: str | None = Field(default=None, min_length=3, max_length=128)
    display_name: str | None = Field(default=None, max_length=255)
    enabled: bool | None = None


class NewsFeedCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    url: str = Field(min_length=8, max_length=1000)
    homepage: str | None = Field(default=None, max_length=1000)
    source_kind: str = Field(default="official_rss", max_length=32)
    enabled: bool = True


class SourceNoticeCreate(BaseModel):
    provider: str = Field(default="aihot", min_length=1, max_length=32)
    external_kind: Literal["item", "story"]
    external_id: str = Field(min_length=1, max_length=255)
    action: Literal["corrected", "withdrawn"]
    reason: str = Field(min_length=1, max_length=2000)
    reference_url: str | None = Field(default=None, max_length=2000)
    confirmation: str = Field(min_length=1, max_length=255)


class NewsFeedUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    url: str | None = Field(default=None, min_length=8, max_length=1000)
    homepage: str | None = Field(default=None, max_length=1000)
    source_kind: str | None = Field(default=None, max_length=32)
    enabled: bool | None = None


class MemberAccountResetPassword(BaseModel):
    new_password: str = Field(min_length=8, max_length=256)


class PaperUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=2000)
    abstract: str | None = Field(default=None, min_length=2, max_length=30000)
    authors: list[str] | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, min_length=1, max_length=4000)
    pdf_url: str | None = Field(default=None, max_length=4000)
    doi: str | None = Field(default=None, max_length=128)
    categories: list[str] | None = Field(default=None, max_length=100)
    published_at: datetime | None = None
