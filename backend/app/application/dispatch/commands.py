"""dispatch.commands：R3 从原 Service 按用例拆分。"""

import uuid

from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.dispatch.common import (
    _assignment_public,
    _lock_ticket_for_dispatch,
    _ticket_state,
)
from app.application.dispatch.queries import read_dispatch_candidates
from app.application.dispatch.strategy import (
    DispatchCandidateData,
    DispatchDecision,
    LeastOpenTicketStrategy,
    ManualDispatchStrategy,
)
from app.application.idempotency import (
    begin_idempotent_command,
    finish_idempotent_command,
)
from app.core.errors import APIError
from app.models.activity import AuditLog, Notification
from app.models.assignments import Assignment
from app.models.common import get_datetime_utc
from app.models.messaging import OutboxEvent
from app.models.teams import TeamMembership
from app.schemas.assignments import (
    CandidateRankingEntry,
    DispatchCandidateListResponse,
    DispatchExplanation,
    DispatchRequest,
    DispatchResponse,
)


def dispatch_ticket(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    idempotency_key: str,
    dispatch_in: DispatchRequest,
) -> DispatchResponse:
    """执行人工或自动首次派发/重派，并在同一事务更新全部业务事实。"""

    payload = {
        "ticket_id": str(ticket_id),
        **dispatch_in.model_dump(mode="json"),
    }
    if session.in_transaction():
        session.rollback()
    with session.begin() as transaction:
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="DISPATCH_TICKET",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return DispatchResponse.model_validate(reservation.replay.body)

        ticket = _lock_ticket_for_dispatch(session=session, ticket_id=ticket_id)
        if ticket.version != dispatch_in.expected_ticket_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The ticket has changed. Reload and try again.",
                details={
                    "ticket_id": str(ticket.id),
                    "expected_ticket_version": dispatch_in.expected_ticket_version,
                    "actual_ticket_version": ticket.version,
                },
            )
        if ticket.status == "CLOSED":
            raise APIError(
                status_code=409,
                code="TICKET_CLOSED",
                message="Closed tickets cannot be dispatched.",
                details={"ticket_id": str(ticket.id)},
            )
        if ticket.status not in (
            "PENDING_ASSIGNMENT",
            "ASSIGNED",
            "IN_PROGRESS",
        ):
            raise APIError(
                status_code=409,
                code="INVALID_TRANSITION",
                message="The ticket cannot be dispatched in its current state.",
                details={
                    "ticket_id": str(ticket.id),
                    "ticket_status": ticket.status,
                },
            )

        active_assignment = session.exec(
            select(Assignment)
            .where(
                col(Assignment.ticket_id) == ticket.id,
                col(Assignment.status).in_(("ASSIGNED", "ACCEPTED")),
            )
            .order_by(
                col(Assignment.assigned_at).desc(),
                col(Assignment.id).desc(),
            )
            .limit(1)
            .with_for_update()
        ).first()
        prefetched_candidates: DispatchCandidateListResponse | None = None
        prefetched_decision: DispatchDecision | None = None
        superseded_assignment_id: uuid.UUID | None = None
        if ticket.status == "PENDING_ASSIGNMENT" and active_assignment is not None:
            raise APIError(
                status_code=409,
                code="ALREADY_ASSIGNED",
                message="The ticket already has an active assignment.",
                details={"ticket_id": str(ticket.id)},
            )
        if ticket.status in ("ASSIGNED", "IN_PROGRESS"):
            if active_assignment is None:
                raise APIError(
                    status_code=409,
                    code="INVALID_TRANSITION",
                    message="The ticket has no active assignment to replace.",
                    details={"ticket_id": str(ticket.id)},
                )
            if dispatch_in.mode == "AUTO":
                prefetched_candidates = read_dispatch_candidates(
                    session=session,
                    ticket_id=ticket.id,
                )
                prefetched_decision = LeastOpenTicketStrategy().choose(
                    tuple(
                        DispatchCandidateData(
                            handler_id=item.handler_id,
                            open_ticket_count=item.open_ticket_count,
                            last_assigned_at=item.last_assigned_at,
                        )
                        for item in prefetched_candidates.items
                    )
                )
                if (
                    prefetched_decision.selected_handler_id
                    == active_assignment.handler_id
                ):
                    raise APIError(
                        status_code=409,
                        code="DUPLICATE_ASSIGNMENT",
                        message="The selected handler already owns this assignment.",
                        details={
                            "ticket_id": str(ticket.id),
                            "assignment_id": str(active_assignment.id),
                        },
                    )
            if (
                dispatch_in.mode == "MANUAL"
                and active_assignment.handler_id == dispatch_in.handler_id
            ):
                raise APIError(
                    status_code=409,
                    code="DUPLICATE_ASSIGNMENT",
                    message="The selected handler already owns this assignment.",
                    details={
                        "ticket_id": str(ticket.id),
                        "assignment_id": str(active_assignment.id),
                    },
                )
            if dispatch_in.reason is None:
                raise APIError(
                    status_code=422,
                    code="REASON_REQUIRED",
                    message="A reason is required when reassigning a ticket.",
                )
            if (
                dispatch_in.expected_assignment_id is None
                or dispatch_in.expected_assignment_version is None
            ):
                raise APIError(
                    status_code=422,
                    code="VALIDATION_ERROR",
                    message="The active assignment version is required.",
                    details={
                        "fields": [
                            {
                                "loc": ["body", "expected_assignment_id"],
                                "message": "Required for reassignment",
                                "type": "missing",
                            },
                            {
                                "loc": ["body", "expected_assignment_version"],
                                "message": "Required for reassignment",
                                "type": "missing",
                            },
                        ]
                    },
                )
            if (
                active_assignment.id != dispatch_in.expected_assignment_id
                or active_assignment.version != dispatch_in.expected_assignment_version
            ):
                raise APIError(
                    status_code=409,
                    code="STALE_VERSION",
                    message="The assignment has changed. Reload and try again.",
                    details={
                        "assignment_id": str(active_assignment.id),
                        "expected_assignment_version": (
                            dispatch_in.expected_assignment_version
                        ),
                        "actual_assignment_version": active_assignment.version,
                    },
                )

        candidates = (
            prefetched_candidates
            if prefetched_candidates is not None
            else read_dispatch_candidates(session=session, ticket_id=ticket.id)
        )
        if prefetched_decision is not None:
            decision = prefetched_decision
        else:
            candidate_data = tuple(
                DispatchCandidateData(
                    handler_id=item.handler_id,
                    open_ticket_count=item.open_ticket_count,
                    last_assigned_at=item.last_assigned_at,
                )
                for item in candidates.items
            )
            if dispatch_in.mode == "MANUAL":
                decision = ManualDispatchStrategy().choose(
                    dispatch_in.handler_id,
                    candidate_data,
                )
            else:
                decision = LeastOpenTicketStrategy().choose(candidate_data)

        selected = (
            next(
                (
                    item
                    for item in candidates.items
                    if item.handler_id == decision.selected_handler_id
                ),
                None,
            )
            if decision.selected_handler_id is not None
            else None
        )
        if selected is None:
            if dispatch_in.mode == "AUTO":
                failure_ticket_id = str(ticket.id)
                failure_ticket_status = ticket.status
                failure_ticket_version = ticket.version
                failure_candidate_count = candidates.candidate_count
                session.add(
                    AuditLog(
                        actor_user_id=actor.user_id,
                        actor_type="USER",
                        action="AUTO_ASSIGN_FAILED",
                        entity_type="TICKET",
                        entity_id=ticket.id,
                        ticket_id=ticket.id,
                        before_state={
                            "status": failure_ticket_status,
                            "version": failure_ticket_version,
                        },
                        after_state={
                            "status": failure_ticket_status,
                            "version": failure_ticket_version,
                        },
                        outcome="FAILED",
                        error_code="NO_ELIGIBLE_HANDLER",
                        request_id=uuid.UUID(actor.request_id),
                        idempotency_key=idempotency_key,
                        detail={
                            "changed_fields": [],
                            "previous_status": failure_ticket_status,
                            "next_status": failure_ticket_status,
                            "strategy_code": decision.strategy_code,
                            "strategy_version": decision.strategy_version,
                            "candidate_count": failure_candidate_count,
                        },
                    )
                )
                session.flush()
                transaction.commit()
            else:
                failure_ticket_id = str(ticket.id)
                failure_candidate_count = candidates.candidate_count
            raise APIError(
                status_code=409,
                code=(
                    "NO_ELIGIBLE_HANDLER"
                    if dispatch_in.mode == "AUTO"
                    else "HANDLER_NOT_ELIGIBLE"
                ),
                message=(
                    "No eligible handler is available for this team."
                    if dispatch_in.mode == "AUTO"
                    else "The selected handler is not eligible for this ticket."
                ),
                details={
                    "ticket_id": failure_ticket_id,
                    "candidate_count": failure_candidate_count,
                    "assignment_changed": False,
                },
            )
        if (
            active_assignment is not None
            and active_assignment.handler_id == selected.handler_id
        ):
            raise APIError(
                status_code=409,
                code="DUPLICATE_ASSIGNMENT",
                message="The selected handler already owns this assignment.",
                details={
                    "ticket_id": str(ticket.id),
                    "assignment_id": str(active_assignment.id),
                },
            )

        now = get_datetime_utc()
        before_state = {"status": ticket.status, "version": ticket.version}
        if active_assignment is not None:
            active_assignment.status = "SUPERSEDED"
            active_assignment.reason = dispatch_in.reason
            active_assignment.version += 1
            session.add(active_assignment)
            session.flush()
            superseded_assignment_id = active_assignment.id
            session.add(
                AuditLog(
                    actor_user_id=actor.user_id,
                    actor_type="USER",
                    action="ASSIGNMENT_SUPERSEDED",
                    entity_type="ASSIGNMENT",
                    entity_id=active_assignment.id,
                    ticket_id=ticket.id,
                    before_state=before_state,
                    after_state={
                        "status": "ASSIGNED",
                        "version": ticket.version + 1,
                    },
                    outcome="SUCCESS",
                    request_id=uuid.UUID(actor.request_id),
                    idempotency_key=idempotency_key,
                    detail={
                        "changed_fields": ["assignment_status", "reason"],
                        "previous_status": before_state["status"],
                        "next_status": "ASSIGNED",
                        "note": dispatch_in.reason,
                    },
                )
            )

        assignment = Assignment(
            ticket_id=ticket.id,
            handler_id=selected.handler_id,
            assigned_by_id=actor.user_id,
            status="ASSIGNED",
            dispatch_mode=dispatch_in.mode,
            strategy_code=decision.strategy_code,
            strategy_version=decision.strategy_version,
            selection_summary={
                "candidate_count": candidates.candidate_count,
                "selected_handler_id": str(selected.handler_id),
                "selected_open_ticket_count": selected.open_ticket_count,
            },
            assigned_at=now,
        )
        session.add(assignment)
        ticket.status = "ASSIGNED"
        ticket.version += 1
        ticket.updated_at = now
        session.add(ticket)

        membership = session.exec(
            select(TeamMembership)
            .where(
                col(TeamMembership.team_id) == ticket.team_id,
                col(TeamMembership.user_id) == selected.handler_id,
            )
            .with_for_update()
        ).one()
        membership.last_assigned_at = now
        session.add(membership)
        session.flush()

        notification = Notification(
            recipient_id=selected.handler_id,
            ticket_id=ticket.id,
            assignment_id=assignment.id,
            notification_type="ASSIGNMENT_RECEIVED",
            payload={
                "title": "你收到一个新工单",
                "message": f"工单“{ticket.title}”已派发给你。",
            },
            created_at=now,
        )
        session.add(notification)
        session.flush()
        session.add(
            OutboxEvent(
                event_type="ASSIGNMENT_RECEIVED",
                aggregate_type="ASSIGNMENT",
                aggregate_id=assignment.id,
                dedup_key=(
                    f"email:assignment:{assignment.id}:ASSIGNMENT_RECEIVED"
                ),
                payload={
                    "notification_id": str(notification.id),
                    "recipient_id": str(selected.handler_id),
                    "ticket_id": str(ticket.id),
                },
                available_at=now,
                created_at=now,
            )
        )
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="ASSIGNMENT_CREATED",
                entity_type="ASSIGNMENT",
                entity_id=assignment.id,
                ticket_id=ticket.id,
                before_state=before_state,
                after_state={"status": ticket.status, "version": ticket.version},
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={
                    "changed_fields": ["status", "active_assignment"],
                    "previous_status": before_state["status"],
                    "next_status": ticket.status,
                    "strategy_code": decision.strategy_code,
                    "strategy_version": decision.strategy_version,
                    "candidate_count": candidates.candidate_count,
                    "selected_handler_id": str(selected.handler_id),
                },
            )
        )

        assignment_public = _assignment_public(session=session, assignment=assignment)
        explanation = DispatchExplanation(
            candidate_count=candidates.candidate_count,
            selected_handler_id=selected.handler_id,
            selected_open_ticket_count=selected.open_ticket_count,
            ranked_candidates=[
                CandidateRankingEntry(
                    rank=rank,
                    handler_id=item.handler_id,
                    open_ticket_count=item.open_ticket_count,
                    last_assigned_at=item.last_assigned_at,
                    selected=item.handler_id == selected.handler_id,
                )
                for rank, item in enumerate(decision.ranked_candidates, start=1)
            ],
        )
        result = DispatchResponse(
            ticket=_ticket_state(ticket),
            assignment=assignment_public,
            superseded_assignment_id=superseded_assignment_id,
            explanation=explanation,
        )
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="DISPATCH_TICKET",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=201,
            response_body=response_body,
            resource_type="ASSIGNMENT",
            resource_id=assignment.id,
        )
        return result
