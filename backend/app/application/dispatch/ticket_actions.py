"""dispatch.ticket_actions：拆分后的派发状态动作。"""

import uuid

from sqlmodel import Session

from app.application.context import ActorContext
from app.application.dispatch.common import (
    _lock_visible_ticket_for_action,
    _ticket_state,
)
from app.application.idempotency import (
    begin_idempotent_command,
    finish_idempotent_command,
)
from app.core.errors import APIError
from app.models.activity import AuditLog
from app.models.common import get_datetime_utc
from app.schemas.assignments import (
    TicketMutationResponse,
)
from app.schemas.tickets import CloseTicketRequest, ReopenTicketRequest


def close_ticket(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    idempotency_key: str,
    close_in: CloseTicketRequest,
) -> TicketMutationResponse:
    """提交人或管理角色关闭待确认工单；评论与关闭共享同一 Ticket 行锁。"""

    payload = {
        "ticket_id": str(ticket_id),
        **close_in.model_dump(mode="json"),
    }
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CLOSE_TICKET",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TicketMutationResponse.model_validate(reservation.replay.body)

        ticket = _lock_visible_ticket_for_action(
            session=session,
            actor=actor,
            ticket_id=ticket_id,
        )
        if ticket.submitter_id != actor.user_id and not actor.has_any_role(
            ("DISPATCHER", "ADMIN")
        ):
            raise APIError(
                status_code=403,
                code="ACTION_FORBIDDEN",
                message="The ticket cannot be closed by this user.",
                details={"ticket_id": str(ticket.id)},
            )
        if ticket.version != close_in.expected_ticket_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The ticket has changed. Reload and try again.",
                details={
                    "expected_ticket_version": close_in.expected_ticket_version,
                    "actual_ticket_version": ticket.version,
                },
            )
        if ticket.status != "PENDING_CONFIRMATION":
            raise APIError(
                status_code=409,
                code="INVALID_TRANSITION",
                message="Only pending-confirmation tickets can be closed.",
                details={
                    "ticket_id": str(ticket.id),
                    "ticket_status": ticket.status,
                },
            )

        before_state = {"status": ticket.status, "version": ticket.version}
        ticket.status = "CLOSED"
        ticket.version += 1
        ticket.updated_at = get_datetime_utc()
        session.add(ticket)
        session.flush()

        detail: dict[str, object] = {
            "changed_fields": ["status"],
            "previous_status": before_state["status"],
            "next_status": ticket.status,
        }
        if close_in.resolution_note is not None:
            detail["note"] = close_in.resolution_note
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="TICKET_CLOSED",
                entity_type="TICKET",
                entity_id=ticket.id,
                ticket_id=ticket.id,
                before_state=before_state,
                after_state={"status": ticket.status, "version": ticket.version},
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail=detail,
            )
        )
        result = TicketMutationResponse(
            ticket=_ticket_state(ticket),
            changed_assignment=None,
            superseded_assignment_id=None,
        )
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CLOSE_TICKET",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="TICKET",
            resource_id=ticket.id,
        )
        return result


def reopen_ticket(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    idempotency_key: str,
    reopen_in: ReopenTicketRequest,
) -> TicketMutationResponse:
    """提交人或管理角色重开已关闭工单，历史 Assignment 保持不可变。"""

    payload = {
        "ticket_id": str(ticket_id),
        **reopen_in.model_dump(mode="json"),
    }
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="REOPEN_TICKET",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TicketMutationResponse.model_validate(reservation.replay.body)

        ticket = _lock_visible_ticket_for_action(
            session=session,
            actor=actor,
            ticket_id=ticket_id,
        )
        if ticket.submitter_id != actor.user_id and not actor.has_any_role(
            ("DISPATCHER", "ADMIN")
        ):
            raise APIError(
                status_code=403,
                code="ACTION_FORBIDDEN",
                message="The ticket cannot be reopened by this user.",
                details={"ticket_id": str(ticket.id)},
            )
        if ticket.version != reopen_in.expected_ticket_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The ticket has changed. Reload and try again.",
                details={
                    "expected_ticket_version": reopen_in.expected_ticket_version,
                    "actual_ticket_version": ticket.version,
                },
            )
        if ticket.status != "CLOSED":
            raise APIError(
                status_code=409,
                code="INVALID_TRANSITION",
                message="Only closed tickets can be reopened.",
                details={
                    "ticket_id": str(ticket.id),
                    "ticket_status": ticket.status,
                },
            )

        before_state = {"status": ticket.status, "version": ticket.version}
        ticket.status = "PENDING_ASSIGNMENT"
        ticket.version += 1
        ticket.updated_at = get_datetime_utc()
        session.add(ticket)
        session.flush()
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="TICKET_REOPENED",
                entity_type="TICKET",
                entity_id=ticket.id,
                ticket_id=ticket.id,
                before_state=before_state,
                after_state={"status": ticket.status, "version": ticket.version},
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={
                    "changed_fields": ["status", "reason"],
                    "previous_status": before_state["status"],
                    "next_status": ticket.status,
                    "note": reopen_in.reason,
                },
            )
        )
        result = TicketMutationResponse(
            ticket=_ticket_state(ticket),
            changed_assignment=None,
            superseded_assignment_id=None,
        )
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="REOPEN_TICKET",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="TICKET",
            resource_id=ticket.id,
        )
        return result
