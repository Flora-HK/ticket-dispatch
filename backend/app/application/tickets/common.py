"""tickets.common：R3 从原 Service 按用例拆分。"""

import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, cast

from sqlalchemy import ColumnElement, exists, or_, true
from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.locking import acquire_team_advisory_lock
from app.core.errors import APIError
from app.models.assignments import Assignment
from app.models.common import TicketAction, TicketStatus
from app.models.identity import User
from app.models.teams import Team
from app.models.tickets import Comment, Ticket
from app.schemas.assignments import AssignmentPublic
from app.schemas.identity import UserSummary
from app.schemas.teams import TeamSummary
from app.schemas.tickets import (
    CommentPublic,
    TicketDetailPublic,
    TicketSummaryPublic,
)

type TicketSortField = Literal["updated_at", "created_at"]


@dataclass(frozen=True, slots=True)
class TicketSort:
    field: TicketSortField
    direction: Literal["asc", "desc"]


TICKET_SORTS = {
    "updated_at:desc": TicketSort(field="updated_at", direction="desc"),
    "updated_at:asc": TicketSort(field="updated_at", direction="asc"),
    "created_at:desc": TicketSort(field="created_at", direction="desc"),
    "created_at:asc": TicketSort(field="created_at", direction="asc"),
}


def _rollback_authentication_read(session: Session) -> None:
    """认证依赖已用同一 Session 读角色；业务事务开始前结束该只读事务。"""

    if session.in_transaction():
        session.rollback()


def _request_uuid(actor: ActorContext) -> uuid.UUID:
    return uuid.UUID(actor.request_id)


def _team_summary(team: Team) -> TeamSummary:
    return TeamSummary(id=team.id, name=team.name)


def _user_summary(user: User) -> UserSummary:
    return UserSummary.model_validate(user)


def false_condition() -> ColumnElement[bool]:
    """没有业务角色时返回空可见集，同时保持查询结构一致。"""

    return col(Ticket.id).is_(None)


def ticket_visibility_condition(actor: ActorContext) -> ColumnElement[bool]:
    """把多角色可见范围合成为 SQL 条件，避免先查全表再由 Python 裁剪。"""

    if actor.has_any_role(("DISPATCHER", "ADMIN")):
        return true()

    conditions: list[ColumnElement[bool]] = []
    if "SUBMITTER" in actor.roles:
        conditions.append(col(Ticket.submitter_id) == actor.user_id)
    if "HANDLER" in actor.roles:
        conditions.append(
            exists(
                select(Assignment.id).where(
                    col(Assignment.ticket_id) == col(Ticket.id),
                    col(Assignment.handler_id) == actor.user_id,
                )
            )
        )
    if not conditions:
        return false_condition()
    return or_(*conditions)


def _load_visible_ticket(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    for_update: bool = False,
) -> tuple[Ticket, Team, User]:
    """读取可见 Ticket；写入时按 Team Advisory → Ticket 行锁并刷新旧对象。"""

    locked_team_id: uuid.UUID | None = None
    if for_update:
        locked_team_id = session.exec(
            select(Ticket.team_id).where(
                col(Ticket.id) == ticket_id,
                ticket_visibility_condition(actor),
            )
        ).first()
        if locked_team_id is None:
            raise APIError(
                status_code=404,
                code="TICKET_NOT_FOUND",
                message="The ticket does not exist.",
            )
        acquire_team_advisory_lock(session=session, team_id=locked_team_id)

    statement = (
        select(Ticket, Team, User)
        .join(Team, col(Ticket.team_id) == col(Team.id))
        .join(User, col(Ticket.submitter_id) == col(User.id))
        .where(
            col(Ticket.id) == ticket_id,
            ticket_visibility_condition(actor),
        )
    )
    if for_update:
        statement = statement.with_for_update(of=Ticket).execution_options(
            populate_existing=True
        )
    row = session.exec(statement).first()
    if row is None:
        raise APIError(
            status_code=404,
            code="TICKET_NOT_FOUND",
            message="The ticket does not exist.",
        )
    if locked_team_id is not None and row[0].team_id != locked_team_id:
        raise RuntimeError("ticket team changed while acquiring team lock")
    return row[0], row[1], row[2]


def _active_assignment(session: Session, ticket_id: uuid.UUID) -> Assignment | None:
    return session.exec(
        select(Assignment)
        .where(
            col(Assignment.ticket_id) == ticket_id,
            col(Assignment.status).in_(("ASSIGNED", "ACCEPTED")),
        )
        .order_by(
            col(Assignment.assigned_at).desc(),
            col(Assignment.id).desc(),
        )
        .limit(1)
    ).first()


def _assignment_public(
    *,
    session: Session,
    assignment: Assignment | None,
) -> AssignmentPublic | None:
    if assignment is None:
        return None
    handler = session.get(User, assignment.handler_id)
    assigned_by = session.get(User, assignment.assigned_by_id)
    if handler is None or assigned_by is None:
        raise RuntimeError("assignment user relationship is missing")
    return AssignmentPublic(
        id=assignment.id,
        ticket_id=assignment.ticket_id,
        handler_id=assignment.handler_id,
        handler=_user_summary(handler),
        assigned_by_id=assignment.assigned_by_id,
        assigned_by=_user_summary(assigned_by),
        status=assignment.status,
        dispatch_mode=assignment.dispatch_mode,
        strategy_code=assignment.strategy_code,
        strategy_version=assignment.strategy_version,
        reason=assignment.reason,
        completion_note=assignment.completion_note,
        assigned_at=assignment.assigned_at,
        responded_at=assignment.responded_at,
        finished_at=assignment.finished_at,
        version=assignment.version,
    )


def _allowed_actions(
    *,
    actor: ActorContext,
    ticket: Ticket,
    active_assignment: Assignment | None,
) -> list[TicketAction]:
    """按契约顺序返回当前 Actor 在当前状态可执行的动作提示。"""

    actions: list[TicketAction] = []
    is_submitter = ticket.submitter_id == actor.user_id
    can_manage = actor.has_any_role(("DISPATCHER", "ADMIN"))

    if ticket.status == "PENDING_ASSIGNMENT" and (
        is_submitter or "ADMIN" in actor.roles
    ):
        actions.append("EDIT")
    if (
        ticket.status in ("PENDING_ASSIGNMENT", "ASSIGNED", "IN_PROGRESS")
        and can_manage
    ):
        actions.append("DISPATCH")
    if ticket.status != "CLOSED":
        actions.append("COMMENT")

    is_current_handler = (
        active_assignment is not None and active_assignment.handler_id == actor.user_id
    )
    if (
        ticket.status == "ASSIGNED"
        and is_current_handler
        and active_assignment is not None
        and active_assignment.status == "ASSIGNED"
    ):
        actions.extend(("ACCEPT", "REJECT"))
    if (
        ticket.status == "IN_PROGRESS"
        and is_current_handler
        and active_assignment is not None
        and active_assignment.status == "ACCEPTED"
    ):
        actions.append("COMPLETE")
    if ticket.status == "PENDING_CONFIRMATION" and (is_submitter or can_manage):
        actions.append("CLOSE")
    if ticket.status == "CLOSED" and (is_submitter or can_manage):
        actions.append("REOPEN")
    return actions


def _ticket_summary(
    *,
    ticket: Ticket,
    team: Team,
    submitter: User,
) -> TicketSummaryPublic:
    return TicketSummaryPublic(
        id=ticket.id,
        team_id=ticket.team_id,
        team=_team_summary(team),
        submitter_id=ticket.submitter_id,
        submitter=_user_summary(submitter),
        title=ticket.title,
        status=cast(TicketStatus, ticket.status),
        version=ticket.version,
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
    )


def _ticket_detail(
    *,
    session: Session,
    actor: ActorContext,
    ticket: Ticket,
    team: Team,
    submitter: User,
) -> TicketDetailPublic:
    active = _active_assignment(session, ticket.id)
    summary = _ticket_summary(ticket=ticket, team=team, submitter=submitter)
    return TicketDetailPublic(
        **summary.model_dump(),
        description=ticket.description,
        active_assignment=_assignment_public(
            session=session,
            assignment=active,
        ),
        allowed_actions=_allowed_actions(
            actor=actor,
            ticket=ticket,
            active_assignment=active,
        ),
    )


def _parse_sort(sort: str) -> TicketSort:
    parsed = TICKET_SORTS.get(sort)
    if parsed is None:
        raise APIError(
            status_code=422,
            code="INVALID_SORT",
            message="The requested ticket sort is not supported.",
        )
    return parsed


def _ensure_utc(value: datetime | None, *, field_name: str) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(value):
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"{field_name} must use UTC.",
        )
    return value.astimezone(UTC)


def _cursor_payload(
    *,
    sort_name: str,
    filters: dict[str, Any],
    value: datetime,
    row_id: uuid.UUID,
) -> str:
    payload = json.dumps(
        {
            "sort": sort_name,
            "filters": filters,
            "value": value.isoformat(),
            "id": str(row_id),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_cursor(
    *,
    cursor: str,
    sort_name: str,
    filters: dict[str, Any],
) -> tuple[datetime, uuid.UUID]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if payload["sort"] != sort_name or payload["filters"] != filters:
            raise ValueError("cursor is bound to another query")
        value = datetime.fromisoformat(payload["value"])
        if value.tzinfo is None:
            raise ValueError("cursor timestamp has no timezone")
        return value, uuid.UUID(payload["id"])
    except (
        binascii.Error,
        UnicodeDecodeError,
        KeyError,
        TypeError,
        ValueError,
        json.JSONDecodeError,
    ) as exc:
        raise APIError(
            status_code=422,
            code="INVALID_CURSOR",
            message="The cursor is invalid for this query.",
        ) from exc


def _comment_public(*, comment: Comment, author: User) -> CommentPublic:
    return CommentPublic(
        id=comment.id,
        ticket_id=comment.ticket_id,
        author=_user_summary(author),
        body=comment.body,
        created_at=comment.created_at,
    )
