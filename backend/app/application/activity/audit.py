"""activity.audit：R3 从原 Service 按用例拆分。"""

import uuid
from datetime import datetime

from sqlalchemy import and_, or_
from sqlmodel import Session, col, select

from app.application.activity.common import (
    _audit_public,
    _cursor_payload,
    _decode_cursor,
    _ensure_utc,
    _invalid_cursor,
    _parse_entity_key,
    _parse_sort,
)
from app.core.errors import APIError
from app.models.activity import AuditLog
from app.models.common import (
    AUDIT_ACTIONS,
    AUDIT_ENTITY_TYPES,
    AUDIT_OUTCOMES,
)
from app.schemas.activity import (
    AuditLogPage,
)


def read_audit_log_page(
    *,
    session: Session,
    entity_type: str | None,
    entity_id: uuid.UUID | None,
    entity_key: str | None,
    ticket_id: uuid.UUID | None,
    actor_user_id: uuid.UUID | None,
    action: str | None,
    outcome: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    cursor: str | None,
    limit: int,
    sort: str,
) -> AuditLogPage:
    """Admin 原始审计查询支持契约字段和 JSONB 复合键定位。"""

    direction = _parse_sort(
        sort=sort,
        allowed={"created_at:desc": "desc", "created_at:asc": "asc"},
    )
    if entity_type is not None and entity_type not in AUDIT_ENTITY_TYPES:
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="The audit entity_type filter is invalid.",
        )
    if action is not None and action not in AUDIT_ACTIONS:
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="The audit action filter is invalid.",
        )
    if outcome is not None and outcome not in AUDIT_OUTCOMES:
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="The audit outcome filter is invalid.",
        )
    parsed_entity_key = _parse_entity_key(entity_key)
    created_from = _ensure_utc(created_from, field_name="created_from")
    created_to = _ensure_utc(created_to, field_name="created_to")
    filters = {
        "entity_type": entity_type,
        "entity_id": str(entity_id) if entity_id else None,
        "entity_key": parsed_entity_key,
        "ticket_id": str(ticket_id) if ticket_id else None,
        "actor_user_id": str(actor_user_id) if actor_user_id else None,
        "action": action,
        "outcome": outcome,
        "created_from": created_from.isoformat() if created_from else None,
        "created_to": created_to.isoformat() if created_to else None,
    }
    statement = select(AuditLog)
    if entity_type is not None:
        statement = statement.where(col(AuditLog.entity_type) == entity_type)
    if entity_id is not None:
        statement = statement.where(col(AuditLog.entity_id) == entity_id)
    if parsed_entity_key is not None:
        statement = statement.where(
            col(AuditLog.entity_key).contains(parsed_entity_key)
        )
    if ticket_id is not None:
        statement = statement.where(col(AuditLog.ticket_id) == ticket_id)
    if actor_user_id is not None:
        statement = statement.where(col(AuditLog.actor_user_id) == actor_user_id)
    if action is not None:
        statement = statement.where(col(AuditLog.action) == action)
    if outcome is not None:
        statement = statement.where(col(AuditLog.outcome) == outcome)
    if created_from is not None:
        statement = statement.where(col(AuditLog.created_at) >= created_from)
    if created_to is not None:
        statement = statement.where(col(AuditLog.created_at) < created_to)
    if cursor is not None:
        cursor_value, raw_cursor_id = _decode_cursor(
            cursor=cursor,
            resource="audit_log",
            sort_name=sort,
            filters=filters,
        )
        try:
            cursor_id = int(raw_cursor_id)
        except ValueError as exc:
            raise _invalid_cursor() from exc
        cursor_condition = (
            or_(
                col(AuditLog.created_at) < cursor_value,
                and_(
                    col(AuditLog.created_at) == cursor_value,
                    col(AuditLog.id) < cursor_id,
                ),
            )
            if direction == "desc"
            else or_(
                col(AuditLog.created_at) > cursor_value,
                and_(
                    col(AuditLog.created_at) == cursor_value,
                    col(AuditLog.id) > cursor_id,
                ),
            )
        )
        statement = statement.where(cursor_condition)
    primary = col(AuditLog.created_at)
    identity = col(AuditLog.id)
    statement = statement.order_by(
        primary.desc() if direction == "desc" else primary.asc(),
        identity.desc() if direction == "desc" else identity.asc(),
    ).limit(limit + 1)
    rows = list(session.exec(statement).all())
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = _cursor_payload(
            resource="audit_log",
            sort_name=sort,
            filters=filters,
            value=last.created_at,
            row_id=last.id,
        )
    return AuditLogPage(
        items=[_audit_public(session, audit) for audit in page],
        next_cursor=next_cursor,
    )
