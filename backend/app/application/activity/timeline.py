"""activity.timeline：R3 从原 Service 按用例拆分。"""

import uuid
from datetime import datetime

from sqlalchemy import and_, or_
from sqlmodel import Session, col, select

from app.application.activity.common import (
    _cursor_payload,
    _decode_cursor,
    _ensure_ticket_visible,
    _ensure_utc,
    _invalid_cursor,
    _parse_sort,
    _timeline_public,
)
from app.application.context import ActorContext
from app.core.errors import APIError
from app.models.activity import AuditLog
from app.models.common import (
    TIMELINE_EVENT_TYPES,
)
from app.schemas.activity import (
    TimelineEventPage,
)


def read_ticket_timeline(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    event_type: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    cursor: str | None,
    limit: int,
    sort: str,
) -> TimelineEventPage:
    """业务时间线继承 Ticket 可见性，只读取白名单事件并按时间正序分页。"""

    _ensure_ticket_visible(session=session, actor=actor, ticket_id=ticket_id)
    _parse_sort(sort=sort, allowed={"created_at:asc": "asc"})
    if event_type is not None and event_type not in TIMELINE_EVENT_TYPES:
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="The timeline event_type filter is invalid.",
        )
    created_from = _ensure_utc(created_from, field_name="created_from")
    created_to = _ensure_utc(created_to, field_name="created_to")
    filters = {
        "ticket_id": str(ticket_id),
        "event_type": event_type,
        "created_from": created_from.isoformat() if created_from else None,
        "created_to": created_to.isoformat() if created_to else None,
    }
    statement = select(AuditLog).where(
        col(AuditLog.ticket_id) == ticket_id,
        col(AuditLog.action).in_(TIMELINE_EVENT_TYPES),
    )
    if event_type is not None:
        statement = statement.where(col(AuditLog.action) == event_type)
    if created_from is not None:
        statement = statement.where(col(AuditLog.created_at) >= created_from)
    if created_to is not None:
        statement = statement.where(col(AuditLog.created_at) < created_to)
    if cursor is not None:
        cursor_value, raw_cursor_id = _decode_cursor(
            cursor=cursor,
            resource="ticket_timeline",
            sort_name=sort,
            filters=filters,
        )
        try:
            cursor_id = int(raw_cursor_id)
        except ValueError as exc:
            raise _invalid_cursor() from exc
        statement = statement.where(
            or_(
                col(AuditLog.created_at) > cursor_value,
                and_(
                    col(AuditLog.created_at) == cursor_value,
                    col(AuditLog.id) > cursor_id,
                ),
            )
        )
    rows = list(
        session.exec(
            statement.order_by(
                col(AuditLog.created_at).asc(),
                col(AuditLog.id).asc(),
            ).limit(limit + 1)
        ).all()
    )
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = _cursor_payload(
            resource="ticket_timeline",
            sort_name=sort,
            filters=filters,
            value=last.created_at,
            row_id=last.id,
        )
    return TimelineEventPage(
        items=[_timeline_public(session, audit) for audit in page],
        next_cursor=next_cursor,
    )
