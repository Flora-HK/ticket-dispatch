"""activity.notifications：R3 从原 Service 按用例拆分。"""

import uuid
from datetime import datetime

from sqlalchemy import and_, or_
from sqlmodel import Session, col, select

from app.application.activity.common import (
    _cursor_payload,
    _decode_cursor,
    _ensure_utc,
    _invalid_cursor,
    _parse_sort,
    _uuid_or_none,
)
from app.application.context import ActorContext
from app.core.errors import APIError
from app.models.activity import Notification
from app.models.common import (
    NOTIFICATION_TYPES,
)
from app.schemas.activity import (
    NotificationPage,
    NotificationPublic,
)


def _notification_public(notification: Notification) -> NotificationPublic:
    payload = notification.payload if isinstance(notification.payload, dict) else {}
    title = payload.get("title")
    message = payload.get("message")
    if not isinstance(title, str) or not isinstance(message, str):
        raise RuntimeError("notification payload is missing public text")
    if notification.notification_type not in NOTIFICATION_TYPES:
        raise RuntimeError("notification type is outside the public whitelist")
    return NotificationPublic(
        id=notification.id,
        notification_type=notification.notification_type,
        ticket_id=notification.ticket_id,
        assignment_id=notification.assignment_id,
        title=title,
        message=message,
        created_at=notification.created_at,
    )


def read_notification_page(
    *,
    session: Session,
    actor: ActorContext,
    notification_type: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
    cursor: str | None,
    limit: int,
    sort: str,
) -> NotificationPage:
    """通知列表从 SQL 边界强制接收人等于当前 Actor，客服端不能跨用户枚举。"""

    direction = _parse_sort(
        sort=sort,
        allowed={"created_at:desc": "desc", "created_at:asc": "asc"},
    )
    if notification_type is not None and notification_type not in NOTIFICATION_TYPES:
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="The notification_type filter is invalid.",
        )
    created_from = _ensure_utc(created_from, field_name="created_from")
    created_to = _ensure_utc(created_to, field_name="created_to")
    filters = {
        "recipient_id": str(actor.user_id),
        "notification_type": notification_type,
        "created_from": created_from.isoformat() if created_from else None,
        "created_to": created_to.isoformat() if created_to else None,
    }
    statement = select(Notification).where(
        col(Notification.recipient_id) == actor.user_id
    )
    if notification_type is not None:
        statement = statement.where(
            col(Notification.notification_type) == notification_type
        )
    if created_from is not None:
        statement = statement.where(col(Notification.created_at) >= created_from)
    if created_to is not None:
        statement = statement.where(col(Notification.created_at) < created_to)
    if cursor is not None:
        cursor_value, raw_cursor_id = _decode_cursor(
            cursor=cursor,
            resource="notification",
            sort_name=sort,
            filters=filters,
        )
        cursor_id = _uuid_or_none(raw_cursor_id)
        if cursor_id is None:
            raise _invalid_cursor()
        cursor_condition = (
            or_(
                col(Notification.created_at) < cursor_value,
                and_(
                    col(Notification.created_at) == cursor_value,
                    col(Notification.id) < cursor_id,
                ),
            )
            if direction == "desc"
            else or_(
                col(Notification.created_at) > cursor_value,
                and_(
                    col(Notification.created_at) == cursor_value,
                    col(Notification.id) > cursor_id,
                ),
            )
        )
        statement = statement.where(cursor_condition)
    primary = col(Notification.created_at)
    identity = col(Notification.id)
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
            resource="notification",
            sort_name=sort,
            filters=filters,
            value=last.created_at,
            row_id=last.id,
        )
    return NotificationPage(
        items=[_notification_public(notification) for notification in page],
        next_cursor=next_cursor,
    )


def read_notification(
    *,
    session: Session,
    actor: ActorContext,
    notification_id: uuid.UUID,
) -> NotificationPublic:
    notification = session.exec(
        select(Notification).where(
            col(Notification.id) == notification_id,
            col(Notification.recipient_id) == actor.user_id,
        )
    ).first()
    if notification is None:
        raise APIError(
            status_code=404,
            code="NOTIFICATION_NOT_FOUND",
            message="The notification does not exist.",
        )
    return _notification_public(notification)
