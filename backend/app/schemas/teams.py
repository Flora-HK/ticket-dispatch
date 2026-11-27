import uuid
from datetime import datetime
from typing import Self

from pydantic import field_validator, model_validator
from sqlmodel import Field, SQLModel

from app.schemas.common import StrictRequestModel
from app.schemas.identity import UserSummary


class TeamSummary(SQLModel):
    id: uuid.UUID
    name: str


class TeamPublic(SQLModel):
    """Team 的稳定公开表示，version 用于后续成员和启停的乐观锁。"""

    id: uuid.UUID
    name: str
    is_active: bool
    version: int
    created_at: datetime


class TeamPage(SQLModel):
    """Team 查询使用 opaque cursor，避免偏移分页在数据变化时跳过记录。"""

    items: list[TeamPublic]
    next_cursor: str | None = None


class TeamCreateRequest(StrictRequestModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def strip_team_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class TeamUpdateRequest(StrictRequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    is_active: bool | None = None
    expected_version: int = Field(ge=1)

    @field_validator("name")
    @classmethod
    def strip_optional_team_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @model_validator(mode="after")
    def require_team_change(self) -> Self:
        if self.name is None and self.is_active is None:
            raise ValueError("at least one team field is required")
        return self


class TeamMembershipPublic(SQLModel):
    id: uuid.UUID
    user: UserSummary
    is_available: bool
    last_assigned_at: datetime | None
    joined_at: datetime


class TeamMembershipPage(SQLModel):
    team_id: uuid.UUID
    team_version: int
    items: list[TeamMembershipPublic]
    next_cursor: str | None = None


class TeamMembershipUpsertRequest(StrictRequestModel):
    is_available: bool
    expected_team_version: int = Field(ge=1)


class TeamMembershipMutationResponse(SQLModel):
    membership: TeamMembershipPublic | None
    removed_user_id: uuid.UUID | None
    team_version: int
