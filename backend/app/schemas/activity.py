import uuid
from datetime import datetime

from sqlmodel import Field, SQLModel

from app.models.common import (
    AssignmentStrategyCode,
    AuditAction,
    AuditActorType,
    AuditEntityType,
    AuditOutcome,
    NotificationType,
    RoleCode,
    TicketStatus,
    TimelineEventType,
)
from app.schemas.common import StateSnapshot
from app.schemas.identity import UserSummary


class AuditDetail(SQLModel):
    """审计公开详情只允许契约列出的受控字段，避免 JSONB 透传敏感内容。"""

    changed_fields: list[str] | None = None
    previous_status: TicketStatus | None = None
    next_status: TicketStatus | None = None
    strategy_code: AssignmentStrategyCode | None = None
    strategy_version: str | None = None
    candidate_count: int | None = None
    selected_handler_id: uuid.UUID | None = None
    role_codes: list[RoleCode] | None = None
    note: str | None = None


class TimelineMetadata(SQLModel):
    """业务时间线只展示状态、派发定位和受控说明，不复用原始审计 detail。"""

    previous_status: TicketStatus | None = None
    next_status: TicketStatus | None = None
    assignment_id: uuid.UUID | None = None
    handler_id: uuid.UUID | None = None
    strategy_code: AssignmentStrategyCode | None = None
    note: str | None = None


class AuditLogPublic(SQLModel):
    id: int
    actor: UserSummary | None
    actor_type: AuditActorType
    action: AuditAction
    entity_type: AuditEntityType
    entity_id: uuid.UUID | None
    entity_key: dict[str, str] | None
    ticket_id: uuid.UUID | None
    before_state: StateSnapshot | None
    after_state: StateSnapshot | None
    outcome: AuditOutcome
    error_code: str | None
    request_id: uuid.UUID
    created_at: datetime
    detail: AuditDetail


class AuditLogPage(SQLModel):
    items: list[AuditLogPublic]
    next_cursor: str | None = None


class TimelineEventPublic(SQLModel):
    id: int
    event_type: TimelineEventType
    actor: UserSummary | None
    ticket_id: uuid.UUID
    summary: str
    occurred_at: datetime
    event_metadata: TimelineMetadata = Field(serialization_alias="metadata")


class TimelineEventPage(SQLModel):
    items: list[TimelineEventPublic]
    next_cursor: str | None = None


class NotificationPublic(SQLModel):
    """通知公开模型不包含 recipient_id、payload 或下一版预留的 read_at。"""

    id: uuid.UUID
    notification_type: NotificationType
    ticket_id: uuid.UUID
    assignment_id: uuid.UUID
    title: str
    message: str
    created_at: datetime


class NotificationPage(SQLModel):
    items: list[NotificationPublic]
    next_cursor: str | None = None
