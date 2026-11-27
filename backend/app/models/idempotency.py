import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.common import get_datetime_utc


class IdempotencyRecord(SQLModel, table=True):
    """保存短期幂等结果，使同键同载荷的重试返回首次响应。"""

    __tablename__ = "idempotency_record"  # pyright: ignore[reportAssignmentType]

    __table_args__ = (
        UniqueConstraint(
            "actor_user_id",
            "command_scope",
            "idempotency_key",
            name="uq_idempotency_actor_scope_key",
        ),
        CheckConstraint(
            "response_status BETWEEN 100 AND 599",
            name="ck_idempotency_response_status",
        ),
        CheckConstraint(
            "expires_at = created_at + INTERVAL '7 days'",
            name="ck_idempotency_expiry",
        ),
        Index("ix_idempotency_record_expires_at", "expires_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    actor_user_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="RESTRICT",
    )
    command_scope: str = Field(max_length=100, nullable=False)
    idempotency_key: str = Field(max_length=255, nullable=False)
    request_hash: str = Field(max_length=128, nullable=False)
    response_status: int = Field(nullable=False)
    response_body: dict[str, Any] = Field(nullable=False, sa_type=JSONB)
    resource_type: str | None = Field(default=None, max_length=50, nullable=True)
    resource_id: uuid.UUID | None = Field(default=None, nullable=True)
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    expires_at: datetime = Field(nullable=False)
