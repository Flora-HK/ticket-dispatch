"""dispatch.common：R3 从原 Service 按用例拆分。"""

import base64
import binascii
import hashlib
import json
import uuid
from datetime import datetime
from typing import cast

from sqlalchemy import func
from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.tickets.common import ticket_visibility_condition
from app.core.errors import APIError
from app.models.assignments import Assignment
from app.models.common import TicketStatus
from app.models.identity import User
from app.models.tickets import Ticket
from app.schemas.assignments import (
    AssignmentPublic,
)
from app.schemas.common import TicketStatePublic
from app.schemas.identity import UserSummary


def _candidate_load_subquery():
    """负载只统计未关闭工单上的当前有效派发，已完成记录不再占用容量。"""

    return (
        select(
            col(Assignment.handler_id).label("handler_id"),
            func.count(func.distinct(Assignment.ticket_id)).label("open_ticket_count"),
        )
        .join(Ticket, col(Assignment.ticket_id) == col(Ticket.id))
        .where(
            col(Assignment.status).in_(("ASSIGNED", "ACCEPTED")),
            col(Ticket.status) != "CLOSED",
        )
        .group_by(col(Assignment.handler_id))
        .subquery()
    )


def _team_lock_id(team_id: uuid.UUID) -> int:
    digest = hashlib.sha256(f"team:{team_id}".encode()).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def _assignment_public(
    *,
    session: Session,
    assignment: Assignment,
) -> AssignmentPublic:
    handler = session.get(User, assignment.handler_id)
    assigned_by = session.get(User, assignment.assigned_by_id)
    if handler is None or assigned_by is None:
        raise RuntimeError("assignment user relationship is missing")
    return AssignmentPublic(
        id=assignment.id,
        ticket_id=assignment.ticket_id,
        handler_id=assignment.handler_id,
        handler=UserSummary.model_validate(handler),
        assigned_by_id=assignment.assigned_by_id,
        assigned_by=UserSummary.model_validate(assigned_by),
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


def _ensure_ticket_visible(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
) -> Ticket:
    ticket = session.exec(
        select(Ticket).where(
            col(Ticket.id) == ticket_id,
            ticket_visibility_condition(actor),
        )
    ).first()
    if ticket is None:
        raise APIError(
            status_code=404,
            code="TICKET_NOT_FOUND",
            message="The ticket does not exist.",
        )
    return ticket


def _assignment_cursor(
    *,
    assignment: Assignment,
    ticket_id: uuid.UUID,
    status_filter: str | None,
) -> str:
    payload = json.dumps(
        {
            "ticket_id": str(ticket_id),
            "status": status_filter,
            "assigned_at": assignment.assigned_at.isoformat(),
            "id": str(assignment.id),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_assignment_cursor(
    *,
    cursor: str,
    ticket_id: uuid.UUID,
    status_filter: str | None,
) -> tuple[datetime, uuid.UUID]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if payload["ticket_id"] != str(ticket_id) or payload["status"] != status_filter:
            raise ValueError("cursor is bound to another query")
        return datetime.fromisoformat(payload["assigned_at"]), uuid.UUID(payload["id"])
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


def _ticket_state(ticket: Ticket) -> TicketStatePublic:
    return TicketStatePublic(
        id=ticket.id,
        status=cast(TicketStatus, ticket.status),
        version=ticket.version,
        updated_at=ticket.updated_at,
    )


def _lock_ticket_for_dispatch(
    *,
    session: Session,
    ticket_id: uuid.UUID,
) -> Ticket:
    ticket_ref = session.get(Ticket, ticket_id)
    if ticket_ref is None:
        raise APIError(
            status_code=404,
            code="TICKET_NOT_FOUND",
            message="The ticket does not exist.",
        )
    session.exec(
        select(func.pg_advisory_xact_lock(_team_lock_id(ticket_ref.team_id)))
    ).one()
    ticket = session.exec(
        select(Ticket)
        .where(col(Ticket.id) == ticket_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if ticket.team_id != ticket_ref.team_id:
        raise RuntimeError("ticket team changed while acquiring team lock")
    return ticket


def _lock_ticket_and_assignment(
    *,
    session: Session,
    actor: ActorContext,
    assignment_id: uuid.UUID,
) -> tuple[Ticket, Assignment]:
    assignment_ref = session.get(Assignment, assignment_id)
    if assignment_ref is None:
        raise APIError(
            status_code=404,
            code="ASSIGNMENT_NOT_FOUND",
            message="The assignment does not exist.",
        )
    ticket_ref = session.get(Ticket, assignment_ref.ticket_id)
    if ticket_ref is None:
        raise APIError(
            status_code=404,
            code="ASSIGNMENT_NOT_FOUND",
            message="The assignment does not exist.",
        )

    session.exec(
        select(func.pg_advisory_xact_lock(_team_lock_id(ticket_ref.team_id)))
    ).one()
    ticket = session.exec(
        select(Ticket)
        .where(col(Ticket.id) == ticket_ref.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    visible_ticket = session.exec(
        select(Ticket.id).where(
            col(Ticket.id) == ticket.id,
            ticket_visibility_condition(actor),
        )
    ).first()
    if visible_ticket is None:
        raise APIError(
            status_code=404,
            code="ASSIGNMENT_NOT_FOUND",
            message="The assignment does not exist.",
        )
    assignment = session.exec(
        select(Assignment)
        .where(col(Assignment.id) == assignment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    if assignment.handler_id != actor.user_id:
        raise APIError(
            status_code=403,
            code="NOT_CURRENT_ASSIGNEE",
            message="Only the current assignee can perform this action.",
            details={"assignment_id": str(assignment.id)},
        )
    return ticket, assignment


def _lock_visible_ticket_for_action(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
) -> Ticket:
    ticket_ref = session.get(Ticket, ticket_id)
    if ticket_ref is None:
        raise APIError(
            status_code=404,
            code="TICKET_NOT_FOUND",
            message="The ticket does not exist.",
        )
    session.exec(
        select(func.pg_advisory_xact_lock(_team_lock_id(ticket_ref.team_id)))
    ).one()
    ticket = session.exec(
        select(Ticket)
        .where(col(Ticket.id) == ticket_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()
    visible = session.exec(
        select(Ticket.id).where(
            col(Ticket.id) == ticket.id,
            ticket_visibility_condition(actor),
        )
    ).first()
    if visible is None:
        raise APIError(
            status_code=404,
            code="TICKET_NOT_FOUND",
            message="The ticket does not exist.",
        )
    return ticket
