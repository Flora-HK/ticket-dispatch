"""activity.notifications：R3 从原 Service 按用例拆分。"""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, or_
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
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
from app.models.activity import Notification, NotificationStreamCursor
from app.models.common import (
    NOTIFICATION_TYPES,
)
from app.schemas.activity import (
    NotificationPage,
    NotificationPublic,
)


@dataclass(frozen=True, slots=True)
class NotificationStreamRecord:
    """内部流记录；持久位置不进入通知公开模型。"""

    position: int
    notification: NotificationPublic


def append_assignment_received_notification(
    *,
    session: Session,
    recipient_id: uuid.UUID,
    ticket_id: uuid.UUID,
    assignment_id: uuid.UUID,
    title: str,
    message: str,
    created_at: datetime,
) -> Notification:
    """在同一事务中写入站内通知并推进接收人的持久流游标。"""

    session.connection().execute(
        postgresql_insert(NotificationStreamCursor)
        .values(recipient_id=recipient_id, last_position=0)
        .on_conflict_do_nothing(index_elements=["recipient_id"])
    )
    cursor = session.exec(
        select(NotificationStreamCursor)
        .where(col(NotificationStreamCursor.recipient_id) == recipient_id)
        .with_for_update()
    ).one()
    notification = Notification(
        recipient_id=recipient_id,
        ticket_id=ticket_id,
        assignment_id=assignment_id,
        notification_type="ASSIGNMENT_RECEIVED",
        payload={
            "title": title,
            "message": message,
        },
        created_at=created_at,
    )
    session.add(notification)
    session.flush()
    if notification.stream_position is None:
        raise RuntimeError("notification stream position was not assigned")
    cursor.last_position = notification.stream_position
    session.add(cursor)
    return notification


def resolve_notification_stream_position(
    *,
    session: Session,
    actor: ActorContext,
    last_event_id: str | None,
) -> int:
    """解析重连游标；首次连接返回当前已提交接收人高水位。"""

    if last_event_id is None:
        cursor = session.get(NotificationStreamCursor, actor.user_id)
        return cursor.last_position if cursor is not None else 0

    try:
        notification_id = uuid.UUID(last_event_id)
    except (TypeError, ValueError):
        raise APIError(
            status_code=422,
            code="INVALID_LAST_EVENT_ID",
            message="The Last-Event-ID header is invalid or not visible.",
        ) from None
    notification = session.exec(
        select(Notification).where(
            col(Notification.id) == notification_id,
            col(Notification.recipient_id) == actor.user_id,
        )
    ).first()
    if notification is None or notification.stream_position is None:
        raise APIError(
            status_code=422,
            code="INVALID_LAST_EVENT_ID",
            message="The Last-Event-ID header is invalid or not visible.",
        )
    return notification.stream_position


def read_notification_stream_batch(
    *,
    session: Session,
    actor: ActorContext,
    after_position: int,
    limit: int,
) -> list[NotificationStreamRecord]:
    """按接收人和持久位置读取一批通知事件。"""

    statement = (
        select(Notification)
        .where(
            col(Notification.recipient_id) == actor.user_id,
            col(Notification.stream_position) > after_position,
        )
        .order_by(col(Notification.stream_position).asc())
        .limit(limit)
    )
    return [
        NotificationStreamRecord(
            position=notification.stream_position,
            notification=_notification_public(notification),
        )
        for notification in session.exec(statement).all()
        if notification.stream_position is not None
    ]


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
