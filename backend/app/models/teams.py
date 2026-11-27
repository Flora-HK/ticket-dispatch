import uuid
from datetime import datetime

from sqlalchemy import Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from app.models.common import get_datetime_utc


class Team(SQLModel, table=True):
    """PRD 中的 Queue 映射为 Team；只有活动 Team 占用名称。"""

    __table_args__ = (
        Index(
            "uq_team_name_active",
            "name",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    name: str = Field(max_length=100, nullable=False)
    is_active: bool = Field(default=True, nullable=False)
    version: int = Field(default=1, nullable=False)
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class TeamMembership(SQLModel, table=True):
    """Handler 的 Team 资格、可用状态和派发排序所需的最近派发时间。"""

    __tablename__ = "team_membership"  # pyright: ignore[reportAssignmentType]

    __table_args__ = (
        UniqueConstraint("team_id", "user_id", name="uq_team_membership_team_user"),
        Index("ix_team_membership_team_available", "team_id", "is_available"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    team_id: uuid.UUID = Field(
        foreign_key="team.id", nullable=False, ondelete="CASCADE"
    )
    user_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    is_available: bool = Field(default=True, nullable=False)
    last_assigned_at: datetime | None = Field(default=None, nullable=True)
    joined_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
