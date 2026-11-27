"""dispatch.responses：拆分后的派发状态动作。"""

import uuid

from sqlmodel import Session

from app.application.context import ActorContext
from app.application.dispatch.common import (
    _assignment_public,
    _lock_ticket_and_assignment,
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
    AcceptAssignmentRequest,
    CompleteAssignmentRequest,
    RejectAssignmentRequest,
    TicketMutationResponse,
)


def accept_assignment(
    *,
    session: Session,
    actor: ActorContext,
    assignment_id: uuid.UUID,
    idempotency_key: str,
    accept_in: AcceptAssignmentRequest,
) -> TicketMutationResponse:
    """当前 Handler 接受派发，Ticket 与 Assignment 在同一事务推进。"""

    payload = {
        "assignment_id": str(assignment_id),
        **accept_in.model_dump(mode="json"),
    }
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="ACCEPT_ASSIGNMENT",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TicketMutationResponse.model_validate(reservation.replay.body)

        ticket, assignment = _lock_ticket_and_assignment(
            session=session,
            actor=actor,
            assignment_id=assignment_id,
        )
        if assignment.status == "SUPERSEDED":
            raise APIError(
                status_code=409,
                code="ASSIGNMENT_SUPERSEDED",
                message="The assignment has been superseded.",
                details={"assignment_id": str(assignment.id)},
            )
        if ticket.version != accept_in.expected_ticket_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The ticket has changed. Reload and try again.",
                details={
                    "expected_ticket_version": accept_in.expected_ticket_version,
                    "actual_ticket_version": ticket.version,
                },
            )
        if assignment.version != accept_in.expected_assignment_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The assignment has changed. Reload and try again.",
                details={
                    "expected_assignment_version": (
                        accept_in.expected_assignment_version
                    ),
                    "actual_assignment_version": assignment.version,
                },
            )
        if ticket.status != "ASSIGNED" or assignment.status != "ASSIGNED":
            raise APIError(
                status_code=409,
                code="INVALID_TRANSITION",
                message="The assignment cannot be accepted in its current state.",
                details={
                    "ticket_id": str(ticket.id),
                    "assignment_id": str(assignment.id),
                    "ticket_status": ticket.status,
                },
            )

        now = get_datetime_utc()
        before_state = {"status": ticket.status, "version": ticket.version}
        assignment.status = "ACCEPTED"
        assignment.responded_at = now
        assignment.version += 1
        ticket.status = "IN_PROGRESS"
        ticket.version += 1
        ticket.updated_at = now
        session.add(assignment)
        session.add(ticket)
        session.flush()

        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="ASSIGNMENT_ACCEPTED",
                entity_type="ASSIGNMENT",
                entity_id=assignment.id,
                ticket_id=ticket.id,
                before_state=before_state,
                after_state={"status": ticket.status, "version": ticket.version},
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={
                    "changed_fields": ["status"],
                    "previous_status": before_state["status"],
                    "next_status": ticket.status,
                },
            )
        )
        result = TicketMutationResponse(
            ticket=_ticket_state(ticket),
            changed_assignment=_assignment_public(
                session=session,
                assignment=assignment,
            ),
            superseded_assignment_id=None,
        )
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="ACCEPT_ASSIGNMENT",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="ASSIGNMENT",
            resource_id=assignment.id,
        )
        return result


def complete_assignment(
    *,
    session: Session,
    actor: ActorContext,
    assignment_id: uuid.UUID,
    idempotency_key: str,
    complete_in: CompleteAssignmentRequest,
) -> TicketMutationResponse:
    """Handler 完成后进入待提交人确认，保留完成说明与完成时间。"""

    payload = {
        "assignment_id": str(assignment_id),
        **complete_in.model_dump(mode="json"),
    }
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="COMPLETE_ASSIGNMENT",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TicketMutationResponse.model_validate(reservation.replay.body)

        ticket, assignment = _lock_ticket_and_assignment(
            session=session,
            actor=actor,
            assignment_id=assignment_id,
        )
        if assignment.status == "SUPERSEDED":
            raise APIError(
                status_code=409,
                code="ASSIGNMENT_SUPERSEDED",
                message="The assignment has been superseded.",
                details={"assignment_id": str(assignment.id)},
            )
        if ticket.version != complete_in.expected_ticket_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The ticket has changed. Reload and try again.",
                details={
                    "expected_ticket_version": complete_in.expected_ticket_version,
                    "actual_ticket_version": ticket.version,
                },
            )
        if assignment.version != complete_in.expected_assignment_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The assignment has changed. Reload and try again.",
                details={
                    "expected_assignment_version": (
                        complete_in.expected_assignment_version
                    ),
                    "actual_assignment_version": assignment.version,
                },
            )
        if ticket.status != "IN_PROGRESS" or assignment.status != "ACCEPTED":
            raise APIError(
                status_code=409,
                code="INVALID_TRANSITION",
                message="The assignment cannot be completed in its current state.",
                details={
                    "ticket_id": str(ticket.id),
                    "assignment_id": str(assignment.id),
                    "ticket_status": ticket.status,
                },
            )

        now = get_datetime_utc()
        before_state = {"status": ticket.status, "version": ticket.version}
        assignment.status = "COMPLETED"
        assignment.completion_note = complete_in.completion_note
        assignment.finished_at = now
        assignment.version += 1
        ticket.status = "PENDING_CONFIRMATION"
        ticket.version += 1
        ticket.updated_at = now
        session.add(assignment)
        session.add(ticket)
        session.flush()

        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="ASSIGNMENT_COMPLETED",
                entity_type="ASSIGNMENT",
                entity_id=assignment.id,
                ticket_id=ticket.id,
                before_state=before_state,
                after_state={"status": ticket.status, "version": ticket.version},
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={
                    "changed_fields": ["status", "completion_note"],
                    "previous_status": before_state["status"],
                    "next_status": ticket.status,
                    "note": "completion_recorded",
                },
            )
        )
        result = TicketMutationResponse(
            ticket=_ticket_state(ticket),
            changed_assignment=_assignment_public(
                session=session,
                assignment=assignment,
            ),
            superseded_assignment_id=None,
        )
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="COMPLETE_ASSIGNMENT",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="ASSIGNMENT",
            resource_id=assignment.id,
        )
        return result


def reject_assignment(
    *,
    session: Session,
    actor: ActorContext,
    assignment_id: uuid.UUID,
    idempotency_key: str,
    reject_in: RejectAssignmentRequest,
) -> TicketMutationResponse:
    """当前 Handler 拒绝派发；Ticket 回到待派发并释放活动 Assignment。"""

    payload = {
        "assignment_id": str(assignment_id),
        **reject_in.model_dump(mode="json"),
    }
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="REJECT_ASSIGNMENT",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TicketMutationResponse.model_validate(reservation.replay.body)

        ticket, assignment = _lock_ticket_and_assignment(
            session=session,
            actor=actor,
            assignment_id=assignment_id,
        )
        if assignment.status == "SUPERSEDED":
            raise APIError(
                status_code=409,
                code="ASSIGNMENT_SUPERSEDED",
                message="The assignment has been superseded.",
                details={"assignment_id": str(assignment.id)},
            )
        if ticket.version != reject_in.expected_ticket_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The ticket has changed. Reload and try again.",
                details={
                    "expected_ticket_version": reject_in.expected_ticket_version,
                    "actual_ticket_version": ticket.version,
                },
            )
        if assignment.version != reject_in.expected_assignment_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The assignment has changed. Reload and try again.",
                details={
                    "expected_assignment_version": (
                        reject_in.expected_assignment_version
                    ),
                    "actual_assignment_version": assignment.version,
                },
            )
        if ticket.status != "ASSIGNED" or assignment.status != "ASSIGNED":
            raise APIError(
                status_code=409,
                code="INVALID_TRANSITION",
                message="The assignment cannot be rejected in its current state.",
                details={
                    "ticket_id": str(ticket.id),
                    "assignment_id": str(assignment.id),
                    "ticket_status": ticket.status,
                },
            )

        now = get_datetime_utc()
        before_state = {"status": ticket.status, "version": ticket.version}
        assignment.status = "REJECTED"
        assignment.reason = reject_in.reason
        assignment.responded_at = now
        assignment.version += 1
        ticket.status = "PENDING_ASSIGNMENT"
        ticket.version += 1
        ticket.updated_at = now
        session.add(assignment)
        session.add(ticket)
        session.flush()

        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="ASSIGNMENT_REJECTED",
                entity_type="ASSIGNMENT",
                entity_id=assignment.id,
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
                    "note": reject_in.reason,
                },
            )
        )
        result = TicketMutationResponse(
            ticket=_ticket_state(ticket),
            changed_assignment=_assignment_public(
                session=session,
                assignment=assignment,
            ),
            superseded_assignment_id=None,
        )
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="REJECT_ASSIGNMENT",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="ASSIGNMENT",
            resource_id=assignment.id,
        )
        return result
