"""dispatch.queries：R3 从原 Service 按用例拆分。"""

import uuid

from sqlalchemy import and_, func, or_
from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.dispatch.common import (
    _assignment_cursor,
    _assignment_public,
    _candidate_load_subquery,
    _decode_assignment_cursor,
    _ensure_ticket_visible,
)
from app.core.errors import APIError
from app.models.assignments import Assignment
from app.models.identity import User, UserRole
from app.models.teams import Team, TeamMembership
from app.models.tickets import Ticket
from app.schemas.assignments import (
    ActiveAssignmentResponse,
    AssignmentPage,
    DispatchCandidateListResponse,
    DispatchCandidatePublic,
)
from app.schemas.identity import UserSummary


def read_dispatch_candidates(
    *,
    session: Session,
    ticket_id: uuid.UUID,
) -> DispatchCandidateListResponse:
    """按负载、最近派发时间和 UUID 稳定排序，供派单员选择处理人。"""

    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        raise APIError(
            status_code=404,
            code="TICKET_NOT_FOUND",
            message="The ticket does not exist.",
        )
    team = session.get(Team, ticket.team_id)
    if (
        team is None
        or not team.is_active
        or ticket.status not in ("PENDING_ASSIGNMENT", "ASSIGNED", "IN_PROGRESS")
    ):
        return DispatchCandidateListResponse(
            ticket_id=ticket.id,
            team_id=ticket.team_id,
            items=[],
            candidate_count=0,
        )

    load = _candidate_load_subquery()
    statement = (
        select(
            User,
            TeamMembership,
            func.coalesce(load.c.open_ticket_count, 0).label("open_ticket_count"),
        )
        .join(TeamMembership, col(TeamMembership.user_id) == col(User.id))
        .join(UserRole, col(UserRole.user_id) == col(User.id))
        .outerjoin(load, load.c.handler_id == User.id)
        .where(
            col(TeamMembership.team_id) == ticket.team_id,
            col(TeamMembership.is_available).is_(True),
            col(User.is_active).is_(True),
            col(User.id) != ticket.submitter_id,
            col(UserRole.role_code) == "HANDLER",
        )
        .order_by(
            func.coalesce(load.c.open_ticket_count, 0),
            col(TeamMembership.last_assigned_at).asc().nullsfirst(),
            col(User.id),
        )
    )
    rows = list(session.exec(statement).all())
    items = [
        DispatchCandidatePublic(
            handler_id=user.id,
            handler=UserSummary.model_validate(user),
            open_ticket_count=int(open_ticket_count),
            last_assigned_at=membership.last_assigned_at,
            rank=rank,
        )
        for rank, (user, membership, open_ticket_count) in enumerate(rows, start=1)
    ]
    return DispatchCandidateListResponse(
        ticket_id=ticket.id,
        team_id=ticket.team_id,
        items=items,
        candidate_count=len(items),
    )


def read_assignment_page(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    status_filter: str | None,
    cursor: str | None,
    limit: int,
) -> AssignmentPage:
    """按派发时间倒序返回完整历史，并继承 Ticket 的资源级可见性。"""

    _ensure_ticket_visible(session=session, actor=actor, ticket_id=ticket_id)
    if status_filter is not None and status_filter not in {
        "ASSIGNED",
        "ACCEPTED",
        "REJECTED",
        "COMPLETED",
        "SUPERSEDED",
    }:
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="The assignment status filter is invalid.",
        )
    statement = select(Assignment).where(col(Assignment.ticket_id) == ticket_id)
    if status_filter is not None:
        statement = statement.where(col(Assignment.status) == status_filter)
    if cursor is not None:
        assigned_at, assignment_id = _decode_assignment_cursor(
            cursor=cursor,
            ticket_id=ticket_id,
            status_filter=status_filter,
        )
        statement = statement.where(
            or_(
                col(Assignment.assigned_at) < assigned_at,
                and_(
                    col(Assignment.assigned_at) == assigned_at,
                    col(Assignment.id) < assignment_id,
                ),
            )
        )
    statement = statement.order_by(
        col(Assignment.assigned_at).desc(),
        col(Assignment.id).desc(),
    ).limit(limit + 1)
    rows = list(session.exec(statement).all())
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = (
        _assignment_cursor(
            assignment=page[-1],
            ticket_id=ticket_id,
            status_filter=status_filter,
        )
        if has_more and page
        else None
    )
    return AssignmentPage(
        items=[
            _assignment_public(session=session, assignment=assignment)
            for assignment in page
        ],
        next_cursor=next_cursor,
    )


def read_active_assignment(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
) -> ActiveAssignmentResponse:
    """当前处理人只由 ASSIGNED/ACCEPTED 历史推导，不读取 Ticket 副本字段。"""

    _ensure_ticket_visible(session=session, actor=actor, ticket_id=ticket_id)
    assignment = session.exec(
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
    return ActiveAssignmentResponse(
        ticket_id=ticket_id,
        assignment=(
            _assignment_public(session=session, assignment=assignment)
            if assignment is not None
            else None
        ),
    )
