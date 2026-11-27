import uuid
from datetime import datetime
from typing import Self

from pydantic import field_validator, model_validator
from sqlmodel import Field, SQLModel

from app.models.common import TicketAction, TicketStatus
from app.schemas.assignments import AssignmentPublic
from app.schemas.common import StrictRequestModel
from app.schemas.identity import UserSummary
from app.schemas.teams import TeamSummary


class TicketCreateRequest(StrictRequestModel):
    team_id: uuid.UUID
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=10000)

    @field_validator("title", "description")
    @classmethod
    def strip_business_text(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class TicketUpdateRequest(StrictRequestModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, min_length=1, max_length=10000)
    expected_version: int = Field(ge=1)

    @field_validator("title", "description")
    @classmethod
    def strip_optional_business_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @model_validator(mode="after")
    def require_body_change(self) -> Self:
        if self.title is None and self.description is None:
            raise ValueError("at least one of title or description is required")
        return self


class CommentCreateRequest(StrictRequestModel):
    body: str = Field(min_length=1, max_length=5000)
    expected_ticket_version: int = Field(ge=1)

    @field_validator("body")
    @classmethod
    def strip_comment_body(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class TicketSummaryPublic(SQLModel):
    id: uuid.UUID
    team_id: uuid.UUID
    team: TeamSummary
    submitter_id: uuid.UUID
    submitter: UserSummary
    title: str
    status: TicketStatus
    version: int
    created_at: datetime
    updated_at: datetime


class TicketDetailPublic(TicketSummaryPublic):
    description: str
    active_assignment: AssignmentPublic | None
    allowed_actions: list[TicketAction]


class TicketPage(SQLModel):
    items: list[TicketSummaryPublic]
    next_cursor: str | None = None


class CommentPublic(SQLModel):
    id: uuid.UUID
    ticket_id: uuid.UUID
    author: UserSummary
    body: str
    created_at: datetime


class CommentPage(SQLModel):
    items: list[CommentPublic]
    next_cursor: str | None = None


class CloseTicketRequest(StrictRequestModel):
    resolution_note: str | None = Field(default=None, max_length=5000)
    expected_ticket_version: int = Field(ge=1)

    @field_validator("resolution_note")
    @classmethod
    def strip_resolution_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class ReopenTicketRequest(StrictRequestModel):
    reason: str = Field(min_length=1, max_length=1000)
    expected_ticket_version: int = Field(ge=1)

    @field_validator("reason")
    @classmethod
    def strip_reopen_reason(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped
