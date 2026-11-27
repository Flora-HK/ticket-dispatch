"""tickets.commands：R3 从原 Service 按用例拆分。"""

import uuid
from typing import Any

from sqlmodel import Session

from app.application.context import ActorContext
from app.application.idempotency import (
    begin_idempotent_command,
    finish_idempotent_command,
)
from app.application.tickets.common import (
    _comment_public,
    _load_visible_ticket,
    _request_uuid,
    _rollback_authentication_read,
    _ticket_detail,
)
from app.core.errors import APIError
from app.models.activity import AuditLog
from app.models.common import get_datetime_utc
from app.models.identity import User
from app.models.teams import Team
from app.models.tickets import Comment, Ticket
from app.schemas.tickets import (
    CommentCreateRequest,
    CommentPublic,
    TicketCreateRequest,
    TicketDetailPublic,
    TicketUpdateRequest,
)


def _audit_ticket_write(
    *,
    session: Session,
    actor: ActorContext,
    action: str,
    ticket: Ticket,
    before_state: dict[str, Any] | None,
    after_state: dict[str, Any],
    idempotency_key: str,
    changed_fields: list[str],
) -> None:
    session.add(
        AuditLog(
            actor_user_id=actor.user_id,
            actor_type="USER",
            action=action,
            entity_type="TICKET",
            entity_id=ticket.id,
            ticket_id=ticket.id,
            before_state=before_state,
            after_state=after_state,
            outcome="SUCCESS",
            request_id=_request_uuid(actor),
            idempotency_key=idempotency_key,
            detail={"changed_fields": changed_fields},
        )
    )


def create_ticket(
    *,
    session: Session,
    actor: ActorContext,
    idempotency_key: str,
    ticket_in: TicketCreateRequest,
) -> TicketDetailPublic:
    """创建待派发 Ticket，并在同一事务写审计和幂等响应。"""

    payload = ticket_in.model_dump(mode="json")
    _rollback_authentication_read(session)
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CREATE_TICKET",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TicketDetailPublic.model_validate(reservation.replay.body)

        team = session.get(Team, ticket_in.team_id)
        if team is None or not team.is_active:
            raise APIError(
                status_code=404,
                code="TEAM_NOT_FOUND",
                message="The team does not exist or is inactive.",
            )

        ticket = Ticket(
            team_id=team.id,
            submitter_id=actor.user_id,
            title=ticket_in.title,
            description=ticket_in.description,
            status="PENDING_ASSIGNMENT",
        )
        session.add(ticket)
        session.flush()
        submitter = session.get(User, actor.user_id)
        if submitter is None:
            raise RuntimeError("authenticated user disappeared during create")

        detail = _ticket_detail(
            session=session,
            actor=actor,
            ticket=ticket,
            team=team,
            submitter=submitter,
        )
        response_body = detail.model_dump(mode="json")
        _audit_ticket_write(
            session=session,
            actor=actor,
            action="TICKET_CREATED",
            ticket=ticket,
            before_state=None,
            after_state={
                "status": ticket.status,
                "version": ticket.version,
            },
            idempotency_key=idempotency_key,
            changed_fields=["team_id", "title", "description", "status"],
        )
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CREATE_TICKET",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=201,
            response_body=response_body,
            resource_type="TICKET",
            resource_id=ticket.id,
        )
        return detail


def update_ticket(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    idempotency_key: str,
    ticket_in: TicketUpdateRequest,
) -> TicketDetailPublic:
    """仅允许创建人或 Admin 修改待派发正文，并用版本和事务阻止覆盖。"""

    payload = {
        "ticket_id": str(ticket_id),
        **ticket_in.model_dump(mode="json", exclude_unset=True),
    }
    _rollback_authentication_read(session)
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="UPDATE_TICKET",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TicketDetailPublic.model_validate(reservation.replay.body)

        ticket, team, submitter = _load_visible_ticket(
            session=session,
            actor=actor,
            ticket_id=ticket_id,
            for_update=True,
        )
        if ticket.submitter_id != actor.user_id and "ADMIN" not in actor.roles:
            raise APIError(
                status_code=403,
                code="ACTION_FORBIDDEN",
                message="Only the submitter or an administrator can edit this ticket.",
            )
        if ticket.version != ticket_in.expected_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The ticket has changed. Reload and try again.",
                details={
                    "ticket_id": str(ticket.id),
                    "expected_ticket_version": ticket_in.expected_version,
                    "actual_ticket_version": ticket.version,
                },
            )
        if ticket.status != "PENDING_ASSIGNMENT":
            raise APIError(
                status_code=409,
                code="INVALID_TRANSITION",
                message="Only pending tickets can be edited.",
                details={
                    "ticket_id": str(ticket.id),
                    "ticket_status": ticket.status,
                },
            )

        before_state = {
            "status": ticket.status,
            "version": ticket.version,
        }
        changed_fields = [
            field
            for field in ("title", "description")
            if getattr(ticket_in, field) is not None
        ]
        updates = ticket_in.model_dump(
            exclude={"expected_version"},
            exclude_none=True,
        )
        ticket.sqlmodel_update(updates)
        ticket.version += 1
        ticket.updated_at = get_datetime_utc()
        session.add(ticket)
        session.flush()

        detail = _ticket_detail(
            session=session,
            actor=actor,
            ticket=ticket,
            team=team,
            submitter=submitter,
        )
        response_body = detail.model_dump(mode="json")
        _audit_ticket_write(
            session=session,
            actor=actor,
            action="TICKET_UPDATED",
            ticket=ticket,
            before_state=before_state,
            after_state={
                "status": ticket.status,
                "version": ticket.version,
            },
            idempotency_key=idempotency_key,
            changed_fields=changed_fields,
        )
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="UPDATE_TICKET",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="TICKET",
            resource_id=ticket.id,
        )
        return detail


def create_comment(
    *,
    session: Session,
    actor: ActorContext,
    ticket_id: uuid.UUID,
    idempotency_key: str,
    comment_in: CommentCreateRequest,
) -> CommentPublic:
    """锁 Ticket 后重新校验可见性、版本和关闭状态，再写评论与审计。"""

    payload = {
        "ticket_id": str(ticket_id),
        **comment_in.model_dump(mode="json"),
    }
    _rollback_authentication_read(session)
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CREATE_COMMENT",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return CommentPublic.model_validate(reservation.replay.body)

        ticket, _team, _submitter = _load_visible_ticket(
            session=session,
            actor=actor,
            ticket_id=ticket_id,
            for_update=True,
        )
        if ticket.version != comment_in.expected_ticket_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The ticket has changed. Reload and try again.",
                details={
                    "ticket_id": str(ticket.id),
                    "expected_ticket_version": comment_in.expected_ticket_version,
                    "actual_ticket_version": ticket.version,
                },
            )
        if ticket.status == "CLOSED":
            raise APIError(
                status_code=409,
                code="TICKET_CLOSED",
                message="Closed tickets cannot receive comments.",
                details={
                    "ticket_id": str(ticket.id),
                    "ticket_status": "CLOSED",
                },
            )

        before_state = {
            "status": ticket.status,
            "version": ticket.version,
        }
        comment = Comment(
            ticket_id=ticket.id,
            author_id=actor.user_id,
            body=comment_in.body,
        )
        session.add(comment)
        ticket.version += 1
        ticket.updated_at = get_datetime_utc()
        session.add(ticket)
        session.flush()

        author = session.get(User, actor.user_id)
        if author is None:
            raise RuntimeError("authenticated user disappeared during comment")
        result = _comment_public(comment=comment, author=author)
        response_body = result.model_dump(mode="json")
        _audit_ticket_write(
            session=session,
            actor=actor,
            action="COMMENT_CREATED",
            ticket=ticket,
            before_state=before_state,
            after_state={
                "status": ticket.status,
                "version": ticket.version,
            },
            idempotency_key=idempotency_key,
            changed_fields=["comments"],
        )
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CREATE_COMMENT",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=201,
            response_body=response_body,
            resource_type="COMMENT",
            resource_id=comment.id,
        )
        return result
