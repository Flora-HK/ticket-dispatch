"""持久消息与外部投递事实。"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Index, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.common import get_datetime_utc


class OutboxEvent(SQLModel, table=True):
    """与业务同事务提交、由独立 Worker 至少一次投递的事件。"""

    __tablename__ = "outbox_event"  # pyright: ignore[reportAssignmentType]

    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_outbox_event_dedup_key"),
        CheckConstraint(
            "event_type IN ('ASSIGNMENT_RECEIVED')",
            name="ck_outbox_event_type",
        ),
        CheckConstraint(
            "aggregate_type IN ('ASSIGNMENT')",
            name="ck_outbox_event_aggregate_type",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'DELIVERED', 'DEAD_LETTER')",
            name="ck_outbox_event_status",
        ),
        CheckConstraint("attempts >= 0", name="ck_outbox_event_attempts"),
        CheckConstraint(
            "(status = 'PENDING' AND delivered_at IS NULL "
            "AND dead_lettered_at IS NULL) OR "
            "(status = 'DELIVERED' AND delivered_at IS NOT NULL "
            "AND dead_lettered_at IS NULL AND locked_at IS NULL) OR "
            "(status = 'DEAD_LETTER' AND dead_lettered_at IS NOT NULL "
            "AND delivered_at IS NULL AND locked_at IS NULL "
            "AND last_error IS NOT NULL)",
            name="ck_outbox_event_terminal_fields",
        ),
        Index(
            "ix_outbox_event_pending_available",
            "status",
            "available_at",
            "id",
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    event_type: str = Field(max_length=50, nullable=False)
    aggregate_type: str = Field(max_length=30, nullable=False)
    aggregate_id: uuid.UUID = Field(nullable=False)
    dedup_key: str = Field(max_length=255, nullable=False)
    payload: dict[str, Any] = Field(nullable=False, sa_type=JSONB)
    status: str = Field(
        default="PENDING",
        max_length=20,
        nullable=False,
        sa_column_kwargs={"server_default": text("'PENDING'")},
    )
    attempts: int = Field(
        default=0,
        nullable=False,
        sa_column_kwargs={"server_default": text("0")},
    )
    available_at: datetime = Field(
        default_factory=get_datetime_utc,
        nullable=False,
    )
    locked_at: datetime | None = Field(default=None, nullable=True)
    locked_by: str | None = Field(default=None, max_length=150, nullable=True)
    last_error: str | None = Field(default=None, sa_type=Text, nullable=True)
    created_at: datetime = Field(
        default_factory=get_datetime_utc,
        nullable=False,
    )
    delivered_at: datetime | None = Field(default=None, nullable=True)
    dead_lettered_at: datetime | None = Field(default=None, nullable=True)
