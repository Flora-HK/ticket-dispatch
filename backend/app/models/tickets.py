import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Index, Text, text
from sqlmodel import Field, SQLModel

from app.models.common import get_datetime_utc


class Ticket(SQLModel, table=True):
    """当前处理人从活动 Assignment 派生，Ticket 不保存重复 assignee 事实。"""

    __table_args__ = (
        CheckConstraint(
            "status IN ("
            "'PENDING_ASSIGNMENT', 'ASSIGNED', 'IN_PROGRESS', "
            "'PENDING_CONFIRMATION', 'CLOSED'"
            ")",
            name="ck_ticket_status",
        ),
        CheckConstraint(
            "char_length(btrim(title)) BETWEEN 1 AND 200",
            name="ck_ticket_title_length",
        ),
        CheckConstraint(
            "char_length(btrim(description)) BETWEEN 1 AND 10000",
            name="ck_ticket_description_length",
        ),
        Index(
            "ix_ticket_team_status_updated_id",
            "team_id",
            "status",
            text("updated_at DESC"),
            text("id DESC"),
        ),
        Index(
            "ix_ticket_submitter_updated_id",
            "submitter_id",
            text("updated_at DESC"),
            text("id DESC"),
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    team_id: uuid.UUID = Field(
        foreign_key="team.id", nullable=False, ondelete="RESTRICT"
    )
    submitter_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="RESTRICT"
    )
    title: str = Field(max_length=200, nullable=False)
    description: str = Field(sa_type=Text, nullable=False)
    status: str = Field(default="PENDING_ASSIGNMENT", max_length=30, nullable=False)
    version: int = Field(
        default=1,
        nullable=False,
        sa_column_kwargs={"server_default": text("1")},
    )
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    updated_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class Comment(SQLModel, table=True):
    """MVP 评论不可编辑、不可删除，审计历史随 Ticket 保留。"""

    __table_args__ = (
        CheckConstraint(
            "char_length(btrim(body)) BETWEEN 1 AND 5000",
            name="ck_comment_body",
        ),
        Index("ix_comment_ticket_created_id", "ticket_id", "created_at", "id"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    ticket_id: uuid.UUID = Field(
        foreign_key="ticket.id", nullable=False, ondelete="RESTRICT"
    )
    author_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="RESTRICT"
    )
    body: str = Field(sa_type=Text, nullable=False)
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
