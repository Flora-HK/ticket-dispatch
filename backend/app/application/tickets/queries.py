"""tickets.queries：R3 从原 Service 按用例拆分。"""

import uuid
from datetime import datetime

from sqlalchemy import and_, exists, or_
from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.tickets.common import (
    _comment_public,
    _cursor_payload,
    _decode_cursor,
    _ensure_utc,
    _load_visible_ticket,
    _parse_sort,
    _ticket_detail,
    _ticket_summary,
    ticket_visibility_condition,
)
from app.core.errors import APIError
from app.models.assignments import Assignment
from app.models.identity import User
from app.models.teams import Team
from app.models.tickets import Comment, Ticket
from app.schemas.tickets import (
    CommentPage,
    TicketDetailPublic,
    TicketPage,
)


def read_ticket_page(
    *,
    session: Session,
    actor: ActorContext,
    team_id: uuid.UUID | None,
    status: str | None,
    submitter_id: uuid.UUID | None,
    assigned_to_me: bool,
    created_from: datetime | None,
    created_to: datetime | None,
    cursor: str | None,
    limit: int,
    sort: str,
) -> TicketPage:
    """在 SQL 中组合可见范围、筛选和键集分页，避免凭详情接口枚举资源。"""

    sort_spec = _parse_sort(sort)
    if status is not None and status not in {
        "PENDING_ASSIGNMENT",
        "ASSIGNED",
        "IN_PROGRESS",
        "PENDING_CONFIRMATION",
        "CLOSED",
    }:
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="The ticket status filter is invalid.",
        )
    if submitter_id is not None and not actor.has_any_role(("DISPATCHER", "ADMIN")):
        raise APIError(
            status_code=403,
            code="ACTION_FORBIDDEN",
            message="Only dispatchers and administrators can filter by submitter.",
        )
    created_from = _ensure_utc(created_from, field_name="created_from")
    created_to = _ensure_utc(created_to, field_name="created_to")

    filters = {
        "team_id": str(team_id) if team_id else None,
        "status": status,
        "submitter_id": str(submitter_id) if submitter_id else None,
        "assigned_to_me": assigned_to_me,
        "created_from": created_from.isoformat() if created_from else None,
        "created_to": created_to.isoformat() if created_to else None,
    }
    statement = (
        select(Ticket, Team, User)
        .join(Team, col(Ticket.team_id) == col(Team.id))
        .join(User, col(Ticket.submitter_id) == col(User.id))
        .where(ticket_visibility_condition(actor))
    )
    if team_id is not None:
        statement = statement.where(col(Ticket.team_id) == team_id)
    if status is not None:
        statement = statement.where(col(Ticket.status) == status)
    if submitter_id is not None:
        statement = statement.where(col(Ticket.submitter_id) == submitter_id)
    if assigned_to_me:
        statement = statement.where(
            exists(
                select(Assignment.id).where(
                    col(Assignment.ticket_id) == col(Ticket.id),
                    col(Assignment.handler_id) == actor.user_id,
                )
            )
        )
    if created_from is not None:
        statement = statement.where(col(Ticket.created_at) >= created_from)
    if created_to is not None:
        statement = statement.where(col(Ticket.created_at) < created_to)

    value_column = (
        col(Ticket.updated_at)
        if sort_spec.field == "updated_at"
        else col(Ticket.created_at)
    )
    if cursor is not None:
        cursor_value, cursor_id = _decode_cursor(
            cursor=cursor,
            sort_name=sort,
            filters=filters,
        )
        if sort_spec.direction == "desc":
            statement = statement.where(
                or_(
                    value_column < cursor_value,
                    and_(
                        value_column == cursor_value,
                        col(Ticket.id) < cursor_id,
                    ),
                )
            )
        else:
            statement = statement.where(
                or_(
                    value_column > cursor_value,
                    and_(
                        value_column == cursor_value,
                        col(Ticket.id) > cursor_id,
                    ),
                )
            )

    order = value_column.desc() if sort_spec.direction == "desc" else value_column.asc()
    id_order = (
        col(Ticket.id).desc() if sort_spec.direction == "desc" else col(Ticket.id).asc()
    )
    statement = statement.order_by(order, id_order).limit(limit + 1)
    rows = list(session.exec(statement).all())
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = [
        _ticket_summary(ticket=ticket, team=team, submitter=submitter)
        for ticket, team, submitter in page_rows
    ]
    next_cursor = None
    if has_more and page_rows:
        last_ticket = page_rows[-1][0]
        last_value = (
            last_ticket.updated_at
            if sort_spec.field == "updated_at"
            else last_ticket.created_at
        )
        next_cursor = _cursor_payload(
            sort_name=sort,
            filters=filters,
            value=last_value,
            row_id=last_ticket.id,
        )
    return TicketPage(items=items, next_cursor=next_cursor)


def read_ticket_detail(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
) -> TicketDetailPublic:
    ticket, team, submitter = _load_visible_ticket(
        session=session,
        actor=actor,
        ticket_id=ticket_id,
    )
    return _ticket_detail(
        session=session,
        actor=actor,
        ticket=ticket,
        team=team,
        submitter=submitter,
    )


def read_comments(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    cursor: str | None,
    limit: int,
) -> CommentPage:
    """评论时间线按创建时间和 UUID 稳定升序，先验证 Ticket 可见性。"""

    _load_visible_ticket(
        session=session,
        actor=actor,
        ticket_id=ticket_id,
    )
    filters = {"ticket_id": str(ticket_id)}
    statement = (
        select(Comment, User)
        .join(User, col(Comment.author_id) == col(User.id))
        .where(col(Comment.ticket_id) == ticket_id)
    )
    if cursor is not None:
        created_at, comment_id = _decode_cursor(
            cursor=cursor,
            sort_name="created_at:asc",
            filters=filters,
        )
        statement = statement.where(
            or_(
                col(Comment.created_at) > created_at,
                and_(
                    col(Comment.created_at) == created_at,
                    col(Comment.id) > comment_id,
                ),
            )
        )
    statement = statement.order_by(
        col(Comment.created_at).asc(),
        col(Comment.id).asc(),
    ).limit(limit + 1)
    rows = list(session.exec(statement).all())
    has_more = len(rows) > limit
    page_rows = rows[:limit]
    items = [
        _comment_public(comment=comment, author=author) for comment, author in page_rows
    ]
    next_cursor = None
    if has_more and page_rows:
        last_comment = page_rows[-1][0]
        next_cursor = _cursor_payload(
            sort_name="created_at:asc",
            filters=filters,
            value=last_comment.created_at,
            row_id=last_comment.id,
        )
    return CommentPage(items=items, next_cursor=next_cursor)
