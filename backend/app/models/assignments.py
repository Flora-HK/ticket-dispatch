import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Index, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.common import get_datetime_utc


class Assignment(SQLModel, table=True):
    """追加式派发历史；部分唯一索引保证每张工单只有一个活动派发。"""

    __table_args__ = (
        CheckConstraint(
            "status IN ('ASSIGNED', 'ACCEPTED', 'REJECTED', 'COMPLETED', 'SUPERSEDED')",
            name="ck_assignment_status",
        ),
        CheckConstraint(
            "dispatch_mode IN ('MANUAL', 'AUTO')",
            name="ck_assignment_dispatch_mode",
        ),
        CheckConstraint(
            "strategy_code IN ('MANUAL', 'LEAST_OPEN_TICKET')",
            name="ck_assignment_strategy_code",
        ),
        CheckConstraint(
            "status NOT IN ('REJECTED', 'SUPERSEDED') OR "
            "(reason IS NOT NULL AND "
            "char_length(btrim(reason)) BETWEEN 1 AND 1000)",
            name="ck_assignment_terminal_reason",
        ),
        CheckConstraint(
            "status <> 'COMPLETED' OR "
            "(completion_note IS NOT NULL AND "
            "char_length(btrim(completion_note)) BETWEEN 1 AND 5000 "
            "AND finished_at IS NOT NULL)",
            name="ck_assignment_completed_fields",
        ),
        Index(
            "uq_assignment_ticket_active",
            "ticket_id",
            unique=True,
            postgresql_where=text("status IN ('ASSIGNED', 'ACCEPTED')"),
        ),
        Index(
            "ix_assignment_ticket_assigned_at",
            "ticket_id",
            text("assigned_at DESC"),
            text("id DESC"),
        ),
        Index(
            "ix_assignment_handler_status_assigned_at",
            "handler_id",
            "status",
            text("assigned_at DESC"),
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    ticket_id: uuid.UUID = Field(
        foreign_key="ticket.id", nullable=False, ondelete="RESTRICT"
    )
    handler_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="RESTRICT"
    )
    assigned_by_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="RESTRICT"
    )
    status: str = Field(default="ASSIGNED", max_length=20, nullable=False)
    dispatch_mode: str = Field(max_length=10, nullable=False)
    strategy_code: str = Field(max_length=30, nullable=False)
    strategy_version: str = Field(max_length=20, nullable=False)
    selection_summary: dict[str, Any] | None = Field(
        default=None, nullable=True, sa_type=JSONB
    )
    reason: str | None = Field(default=None, sa_type=Text, nullable=True)
    completion_note: str | None = Field(default=None, sa_type=Text, nullable=True)
    assigned_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    responded_at: datetime | None = Field(default=None, nullable=True)
    finished_at: datetime | None = Field(default=None, nullable=True)
    version: int = Field(
        default=1,
        nullable=False,
        sa_column_kwargs={"server_default": text("1")},
    )
