"""governance.teams：R3 从原 Service 按用例拆分。"""

import uuid

from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.governance.common import _team_public
from app.application.idempotency import (
    begin_idempotent_command,
    finish_idempotent_command,
)
from app.core.errors import APIError
from app.models.activity import AuditLog
from app.models.teams import Team
from app.schemas.teams import (
    TeamCreateRequest,
    TeamPublic,
    TeamUpdateRequest,
)


def create_team_managed(
    *,
    session: Session,
    actor: ActorContext,
    idempotency_key: str,
    team_in: TeamCreateRequest,
) -> TeamPublic:
    payload = team_in.model_dump(mode="json")
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CREATE_TEAM",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TeamPublic.model_validate(reservation.replay.body)
        existing = session.exec(
            select(Team.id).where(
                col(Team.name) == team_in.name,
                col(Team.is_active).is_(True),
            )
        ).first()
        if existing is not None:
            raise APIError(
                status_code=409,
                code="TEAM_NAME_CONFLICT",
                message="An active team with this name already exists.",
            )
        team = Team(name=team_in.name)
        session.add(team)
        session.flush()
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="TEAM_MEMBER_CHANGED",
                entity_type="TEAM",
                entity_id=team.id,
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={"changed_fields": ["name", "is_active"]},
            )
        )
        result = _team_public(team)
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CREATE_TEAM",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=201,
            response_body=result.model_dump(mode="json"),
            resource_type="TEAM",
            resource_id=team.id,
        )
        return result


def update_team_managed(
    *,
    session: Session,
    actor: ActorContext,
    team_id: uuid.UUID,
    idempotency_key: str,
    team_in: TeamUpdateRequest,
) -> TeamPublic:
    payload = {
        "team_id": str(team_id),
        **team_in.model_dump(mode="json", exclude_unset=True),
    }
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="UPDATE_TEAM",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TeamPublic.model_validate(reservation.replay.body)
        team = session.exec(
            select(Team)
            .where(col(Team.id) == team_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if team is None:
            raise APIError(
                status_code=404,
                code="TEAM_NOT_FOUND",
                message="The team does not exist.",
            )
        if team.version != team_in.expected_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The team has changed. Reload and try again.",
                details={
                    "expected_version": team_in.expected_version,
                    "actual_version": team.version,
                },
            )
        if team_in.name is not None:
            existing = session.exec(
                select(Team.id).where(
                    col(Team.name) == team_in.name,
                    col(Team.is_active).is_(True),
                    col(Team.id) != team.id,
                )
            ).first()
            if existing is not None:
                raise APIError(
                    status_code=409,
                    code="TEAM_NAME_CONFLICT",
                    message="An active team with this name already exists.",
                )
        updates = team_in.model_dump(
            exclude={"expected_version"},
            exclude_none=True,
        )
        team.sqlmodel_update(updates)
        team.version += 1
        session.add(team)
        session.flush()
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="TEAM_MEMBER_CHANGED",
                entity_type="TEAM",
                entity_id=team.id,
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={"changed_fields": sorted(updates)},
            )
        )
        result = _team_public(team)
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="UPDATE_TEAM",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=result.model_dump(mode="json"),
            resource_type="TEAM",
            resource_id=team.id,
        )
        return result
