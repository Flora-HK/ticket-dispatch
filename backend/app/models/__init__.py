"""数据库事实模型与稳定领域枚举；API DTO 位于 app.schemas。"""

from sqlmodel import SQLModel

from app.models.activity import AuditLog, Notification, NotificationStreamCursor
from app.models.assignments import Assignment
from app.models.common import (
    ASSIGNMENT_STATUSES,
    ASSIGNMENT_STRATEGY_CODES,
    AUDIT_ACTIONS,
    AUDIT_ACTOR_TYPES,
    AUDIT_ENTITY_TYPES,
    AUDIT_OUTCOMES,
    DISPATCH_MODES,
    IDEMPOTENCY_RETENTION,
    NOTIFICATION_TYPES,
    OUTBOX_EVENT_TYPES,
    OUTBOX_STATUSES,
    ROLE_CODES,
    TICKET_STATUSES,
    TIMELINE_EVENT_TYPES,
    AssignmentStrategyCode,
    AuditAction,
    AuditActorType,
    AuditEntityType,
    AuditOutcome,
    NotificationType,
    OutboxStatus,
    RoleCode,
    TicketAction,
    TicketStatus,
    TimelineEventType,
    get_datetime_utc,
)
from app.models.idempotency import IdempotencyRecord
from app.models.identity import User, UserRole
from app.models.messaging import OutboxEvent
from app.models.teams import Team, TeamMembership
from app.models.tickets import Comment, Ticket

__all__ = [
    "ASSIGNMENT_STATUSES",
    "ASSIGNMENT_STRATEGY_CODES",
    "AUDIT_ACTIONS",
    "AUDIT_ACTOR_TYPES",
    "AUDIT_ENTITY_TYPES",
    "AUDIT_OUTCOMES",
    "DISPATCH_MODES",
    "IDEMPOTENCY_RETENTION",
    "NOTIFICATION_TYPES",
    "OUTBOX_EVENT_TYPES",
    "OUTBOX_STATUSES",
    "ROLE_CODES",
    "TICKET_STATUSES",
    "TIMELINE_EVENT_TYPES",
    "Assignment",
    "AssignmentStrategyCode",
    "AuditAction",
    "AuditActorType",
    "AuditEntityType",
    "AuditLog",
    "AuditOutcome",
    "Comment",
    "IdempotencyRecord",
    "Notification",
    "NotificationStreamCursor",
    "NotificationType",
    "OutboxEvent",
    "OutboxStatus",
    "RoleCode",
    "SQLModel",
    "Team",
    "TeamMembership",
    "Ticket",
    "TicketAction",
    "TicketStatus",
    "TimelineEventType",
    "User",
    "UserRole",
    "get_datetime_utc",
]
