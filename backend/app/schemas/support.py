"""Public contracts for member support and scoped Agent work."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TicketStatus = Literal[
    "pending", "processing", "needs_info", "pending_verification", "resolved", "closed"
]
TicketVisibility = Literal["public", "private"]
TicketType = Literal["bug", "suggestion", "other"]
TicketModule = Literal["papers", "topics", "directions", "materials", "news", "account", "other"]


class SupportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ResourceRef(SupportRequest):
    kind: Literal["paper", "recommendation", "topic", "direction"]
    id: str = Field(min_length=1, max_length=128)


class TicketContext(SupportRequest):
    page_path: str = Field(default="", max_length=512)
    browser: str = Field(default="", max_length=256)
    viewport_width: int | None = Field(default=None, ge=0, le=20000)
    viewport_height: int | None = Field(default=None, ge=0, le=20000)
    occurred_at: datetime | None = None
    frontend_release: str = Field(default="unknown", max_length=128)
    resource_refs: list[ResourceRef] = Field(default_factory=list, max_length=8)


class UploadSessionRequest(SupportRequest):
    purpose: Literal["ticket", "entry"] = "ticket"
    ticket_key: str | None = Field(default=None, max_length=128)


class TicketCreate(SupportRequest):
    upload_session_id: str = Field(min_length=36, max_length=36)
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=10000)
    issue_type: TicketType = "bug"
    module: TicketModule = "other"
    visibility: TicketVisibility = "public"
    reproduction: str = Field(default="", max_length=10000)
    expected_result: str = Field(default="", max_length=10000)
    actual_result: str = Field(default="", max_length=10000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=9)
    context: TicketContext = Field(default_factory=TicketContext)


class VersionedRequest(SupportRequest):
    expected_revision: int = Field(ge=1)
    idempotency_key: str = Field(min_length=8, max_length=128)


class EntryCreate(VersionedRequest):
    body: str = Field(min_length=1, max_length=10000)
    visibility: Literal["public", "internal"] = "public"
    upload_session_id: str | None = Field(default=None, min_length=36, max_length=36)
    attachment_ids: list[str] = Field(default_factory=list, max_length=9)
    resume_processing: bool = False


class TicketPatch(VersionedRequest):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, min_length=1, max_length=10000)
    issue_type: TicketType | None = None
    module: TicketModule | None = None
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    reproduction: str | None = Field(default=None, max_length=10000)
    expected_result: str | None = Field(default=None, max_length=10000)
    actual_result: str | None = Field(default=None, max_length=10000)


class TicketTransition(VersionedRequest):
    status: TicketStatus
    reason: str = Field(default="", max_length=4000)
    public_summary: str = Field(default="", max_length=4000)
    verification_steps: str = Field(default="", max_length=4000)
    release_status: Literal["local_verified", "deployed", "config_applied", "answered"] | None = (
        None
    )
    duplicate_ticket_key: str | None = Field(default=None, max_length=128)


class VisibilityChange(VersionedRequest):
    visibility: TicketVisibility
    reason: str = Field(default="", max_length=4000)


class AssignmentRequest(VersionedRequest):
    agent_token_id: str | None = Field(default=None, max_length=36)
    reason: str = Field(min_length=1, max_length=4000)


class AgentWorklog(VersionedRequest):
    run_id: str = Field(min_length=1, max_length=128)
    summary: str = Field(min_length=1, max_length=10000)
    root_cause: str = Field(default="", max_length=10000)
    changes: str = Field(default="", max_length=10000)
    code_refs: list[str] = Field(default_factory=list, max_length=30)
    verification: str = Field(default="", max_length=10000)
    release_status: Literal["local_verified", "deployed", "config_applied", "answered"] = (
        "local_verified"
    )
    public_summary: str = Field(default="", max_length=4000)
    public_verification: str = Field(default="", max_length=4000)
    next_status: Literal["processing", "needs_info", "pending_verification"] | None = None
    upload_session_id: str | None = Field(default=None, min_length=36, max_length=36)
    attachment_ids: list[str] = Field(default_factory=list, max_length=9)

    @field_validator("code_refs")
    @classmethod
    def bounded_references(cls, values: list[str]) -> list[str]:
        if any(len(value) > 1024 for value in values):
            raise ValueError("代码引用过长")
        return values


class NotificationSettingsRequest(SupportRequest):
    expected_revision: int = Field(ge=0)
    enabled: bool
    recipient_open_id: str | None = Field(default=None, max_length=128)


class NotificationTestRequest(SupportRequest):
    recipient_open_id: str = Field(min_length=4, max_length=128)


class AgentTokenCreate(SupportRequest):
    name: str = Field(min_length=1, max_length=120)
    permission: Literal["read", "work"] = "read"
    access_scope: Literal["selected", "all"] = "selected"
    ticket_keys: list[str] = Field(default_factory=list, max_length=100)
    expires_days: int = Field(default=90, ge=1, le=365)


class SupportError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details
