import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.common import get_datetime_utc


class AuditLog(SQLModel, table=True):
    """记录关键写操作、状态变化和可预期失败；数据库 Trigger 保证记录不可变。"""

    __tablename__ = "audit_log"  # pyright: ignore[reportAssignmentType]

    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('USER', 'SYSTEM')",
            name="ck_audit_log_actor_type",
        ),
        CheckConstraint(
            "(actor_type = 'SYSTEM' AND actor_user_id IS NULL) OR "
            "(actor_type = 'USER' AND actor_user_id IS NOT NULL)",
            name="ck_audit_log_actor_binding",
        ),
        CheckConstraint(
            "action IN ("
            "'TICKET_CREATED', 'TICKET_UPDATED', 'COMMENT_CREATED', "
            "'ASSIGNMENT_CREATED', 'ASSIGNMENT_ACCEPTED', "
            "'ASSIGNMENT_REJECTED', 'ASSIGNMENT_COMPLETED', "
            "'ASSIGNMENT_SUPERSEDED', 'TICKET_COMPLETED', 'TICKET_CLOSED', "
            "'TICKET_REOPENED', 'USER_ROLES_CHANGED', "
            "'USER_STATUS_CHANGED', 'TEAM_MEMBER_CHANGED', "
            "'AUTO_ASSIGN_FAILED'"
            ")",
            name="ck_audit_log_action",
        ),
        CheckConstraint(
            "entity_type IN ("
            "'TICKET', 'ASSIGNMENT', 'USER', 'USER_ROLE', "
            "'TEAM', 'TEAM_MEMBERSHIP'"
            ")",
            name="ck_audit_log_entity_type",
        ),
        CheckConstraint(
            "outcome IN ('SUCCESS', 'FAILED')",
            name="ck_audit_log_outcome",
        ),
        Index(
            "ix_audit_log_entity_created_at",
            "entity_type",
            "entity_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_audit_log_ticket_created_at",
            "ticket_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_audit_log_actor_created_at",
            "actor_user_id",
            text("created_at DESC"),
        ),
        Index("ix_audit_log_request_id", "request_id"),
    )

    id: int | None = Field(
        default=None,
        primary_key=True,
        sa_type=BigInteger,
    )
    actor_user_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="user.id",
        nullable=True,
        ondelete="RESTRICT",
    )
    actor_type: str = Field(max_length=20, nullable=False)
    action: str = Field(max_length=50, nullable=False)
    entity_type: str = Field(max_length=30, nullable=False)
    entity_id: uuid.UUID | None = Field(default=None, nullable=True)
    entity_key: dict[str, str] | None = Field(
        default=None,
        nullable=True,
        sa_type=JSONB,
    )
    ticket_id: uuid.UUID | None = Field(
        default=None,
        foreign_key="ticket.id",
        nullable=True,
        ondelete="RESTRICT",
    )
    before_state: dict[str, Any] | None = Field(
        default=None,
        nullable=True,
        sa_type=JSONB,
    )
    after_state: dict[str, Any] | None = Field(
        default=None,
        nullable=True,
        sa_type=JSONB,
    )
    outcome: str = Field(max_length=20, nullable=False)
    error_code: str | None = Field(default=None, max_length=100, nullable=True)
    request_id: uuid.UUID = Field(nullable=False)
    idempotency_key: str | None = Field(default=None, max_length=255, nullable=True)
    detail: dict[str, Any] = Field(
        default_factory=dict,
        nullable=False,
        sa_type=JSONB,
        sa_column_kwargs={"server_default": text("'{}'::jsonb")},
    )
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class Notification(SQLModel, table=True):
    """保存站内派发通知；MVP 不提供已读写入或外部投递。"""

    __table_args__ = (
        UniqueConstraint(
            "recipient_id",
            "assignment_id",
            "notification_type",
            name="uq_notification_recipient_assignment_type",
        ),
        CheckConstraint(
            "notification_type IN ('ASSIGNMENT_RECEIVED')",
            name="ck_notification_type",
        ),
        Index(
            "ix_notification_recipient_created_at",
            "recipient_id",
            text("created_at DESC"),
        ),
        Index(
            "ix_notification_recipient_stream_position",
            "recipient_id",
            "stream_position",
            unique=True,
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    recipient_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="RESTRICT",
    )
    ticket_id: uuid.UUID = Field(
        foreign_key="ticket.id",
        nullable=False,
        ondelete="RESTRICT",
    )
    assignment_id: uuid.UUID = Field(
        foreign_key="assignment.id",
        nullable=False,
        ondelete="RESTRICT",
    )
    notification_type: str = Field(max_length=50, nullable=False)
    payload: dict[str, Any] = Field(nullable=False, sa_type=JSONB)
    stream_position: int | None = Field(
        default=None,
        sa_column=Column(
            BigInteger,
            nullable=False,
            server_default=text(
                "nextval('notification_stream_position_seq'::regclass)"
            ),
        ),
    )
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    read_at: datetime | None = Field(default=None, nullable=True)


class NotificationStreamCursor(SQLModel, table=True):
    """保存每个通知接收人已经提交的持久流位置。"""

    __tablename__ = "notification_stream_cursor"  # pyright: ignore[reportAssignmentType]

    __table_args__ = (
        CheckConstraint(
            "last_position >= 0",
            name="ck_notification_stream_cursor_position",
        ),
    )

    recipient_id: uuid.UUID = Field(
        foreign_key="user.id",
        primary_key=True,
        ondelete="RESTRICT",
    )
    last_position: int = Field(
        default=0,
        sa_column=Column(
            BigInteger,
            nullable=False,
            server_default=text("0"),
        ),
    )
