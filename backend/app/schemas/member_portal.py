from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class MemberLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=256)


class MemberChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=8, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class MemberSessionResponse(BaseModel):
    username: str
    display_name: str | None
    csrf_token: str
    expires_at: datetime


class MemberChatInfo(BaseModel):
    chat_id: str
    chat_name: str | None
    member_profile_id: int
    enabled: bool


class MemberMeResponse(BaseModel):
    username: str
    display_name: str | None
    open_id: str
    last_login_at: datetime | None
    chats: list[MemberChatInfo]
    single_user_mode: bool = False


class MemberFeedbackRequest(BaseModel):
    paper_id: int = Field(gt=0)
    action: str = Field(min_length=1, max_length=20)


class PaperCommentRequest(BaseModel):
    paper_id: int = Field(gt=0)
    content: str = Field(min_length=1, max_length=1000)


class MemberProfileSelfUpdate(BaseModel):
    classic_enabled: bool | None = None
    research_direction: str | None = Field(default=None, max_length=4000)
    keywords: list[str] | None = Field(default=None, max_length=100)
    negative_keywords: list[str] | None = Field(default=None, max_length=100)


class MemberFollowCreate(BaseModel):
    kind: Literal["author", "venue", "source"]
    display_name: str = Field(min_length=1, max_length=255)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    s2_author_id: str | None = Field(default=None, max_length=128)
    orcid: str | None = Field(default=None, max_length=64)
    homepage: str | None = Field(default=None, max_length=1000)
    feed_url: str | None = Field(default=None, max_length=1000)
    feed_name: str | None = Field(default=None, max_length=255)


class MemberFollowUpdate(BaseModel):
    enabled: bool | None = None
    weight: float | None = Field(default=None, ge=0.1, le=5.0)
    aliases: list[str] | None = Field(default=None, max_length=20)


class MemberPaperSourcePrefsUpdate(BaseModel):
    openalex: bool | None = None
    arxiv: bool = True
    semantic_scholar: bool = True
    pubmed: bool = False


class MemberFollowSubmitRequest(BaseModel):
    chat_id: str = Field(min_length=3, max_length=128)
    reason: str | None = Field(default=None, max_length=500)


class MemberFollowReviewRequest(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=500)


class MemberNewsFeedPrefItem(BaseModel):
    feed_id: int = Field(gt=0)
    enabled: bool = True


class MemberNewsFeedsUpdate(BaseModel):
    feeds: list[MemberNewsFeedPrefItem] = Field(default_factory=list, max_length=200)
    add_url: str | None = Field(default=None, max_length=1000)
    add_name: str | None = Field(default=None, max_length=255)
    reset_to_default: bool = False
