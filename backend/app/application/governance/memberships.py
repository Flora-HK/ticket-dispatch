"""governance.memberships：R3 从原 Service 按用例拆分。"""

import uuid

from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.governance.common import (
    _decode_membership_cursor,
    _membership_cursor,
    _membership_public,
)
from app.application.idempotency import (
    begin_idempotent_command,
    finish_idempotent_command,
)
from app.core.errors import APIError
from app.models.activity import AuditLog
from app.models.identity import User
from app.models.teams import Team, TeamMembership
from app.schemas.teams import (
    TeamMembershipMutationResponse,
    TeamMembershipPage,
    TeamMembershipUpsertRequest,
)


def list_team_members(
    *,
    session: Session,
    actor: ActorContext,
    team_id: uuid.UUID,
    is_available: bool | None,
    cursor: str | None,
    limit: int,
) -> TeamMembershipPage:
    team = session.get(Team, team_id)
    if team is None or (not team.is_active and "ADMIN" not in actor.roles):
        raise APIError(
            status_code=404,
            code="TEAM_NOT_FOUND",
            message="The team does not exist.",
        )
    statement = select(TeamMembership).where(col(TeamMembership.team_id) == team.id)
    if is_available is not None:
        statement = statement.where(col(TeamMembership.is_available) == is_available)
    if cursor is not None:
        joined_at, membership_id = _decode_membership_cursor(
            cursor=cursor,
            team_id=team.id,
            is_available=is_available,
        )
        statement = statement.where(
            (col(TeamMembership.joined_at) > joined_at)
            | (
                (col(TeamMembership.joined_at) == joined_at)
                & (col(TeamMembership.id) > membership_id)
            )
        )
    statement = statement.order_by(
        col(TeamMembership.joined_at),
        col(TeamMembership.id),
    ).limit(limit + 1)
    rows = list(session.exec(statement).all())
    has_more = len(rows) > limit
    page = rows[:limit]
    return TeamMembershipPage(
        team_id=team.id,
        team_version=team.version,
        items=[_membership_public(session=session, membership=row) for row in page],
        next_cursor=(
            _membership_cursor(
                membership=page[-1],
                team_id=team.id,
                is_available=is_available,
            )
            if has_more and page
            else None
        ),
    )


def upsert_team_member(
    *,
    session: Session,
    actor: ActorContext,
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    idempotency_key: str,
    membership_in: TeamMembershipUpsertRequest,
) -> TeamMembershipMutationResponse:
    payload = {
        "team_id": str(team_id),
        "user_id": str(user_id),
        **membership_in.model_dump(mode="json"),
    }
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="UPSERT_TEAM_MEMBER",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TeamMembershipMutationResponse.model_validate(
                reservation.replay.body
            )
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
        if team.version != membership_in.expected_team_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The team has changed. Reload and try again.",
                details={
                    "expected_version": membership_in.expected_team_version,
                    "actual_version": team.version,
                },
            )
        user = session.get(User, user_id)
        if user is None:
            raise APIError(
                status_code=404,
                code="USER_NOT_FOUND",
                message="The user does not exist.",
            )
        membership = session.exec(
            select(TeamMembership)
            .where(
                col(TeamMembership.team_id) == team.id,
                col(TeamMembership.user_id) == user.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if membership is None:
            membership = TeamMembership(
                team_id=team.id,
                user_id=user.id,
                is_available=membership_in.is_available,
            )
        else:
            membership.is_available = membership_in.is_available
        session.add(membership)
        team.version += 1
        session.add(team)
        session.flush()
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="TEAM_MEMBER_CHANGED",
                entity_type="TEAM_MEMBERSHIP",
                entity_id=membership.id,
                entity_key={
                    "team_id": str(team.id),
                    "user_id": str(user.id),
                },
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={"changed_fields": ["is_available"]},
            )
        )
        result = TeamMembershipMutationResponse(
            membership=_membership_public(session=session, membership=membership),
            removed_user_id=None,
            team_version=team.version,
        )
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="UPSERT_TEAM_MEMBER",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=result.model_dump(mode="json"),
            resource_type="TEAM_MEMBERSHIP",
            resource_id=membership.id,
        )
        return result


def remove_team_member(
    *,
    session: Session,
    actor: ActorContext,
    team_id: uuid.UUID,
    user_id: uuid.UUID,
    expected_team_version: int,
    idempotency_key: str,
) -> TeamMembershipMutationResponse:
    payload = {
        "team_id": str(team_id),
        "user_id": str(user_id),
        "expected_team_version": expected_team_version,
    }
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="REMOVE_TEAM_MEMBER",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return TeamMembershipMutationResponse.model_validate(
                reservation.replay.body
            )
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
        if team.version != expected_team_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The team has changed. Reload and try again.",
                details={
                    "expected_version": expected_team_version,
                    "actual_version": team.version,
                },
            )
        membership = session.exec(
            select(TeamMembership)
            .where(
                col(TeamMembership.team_id) == team.id,
                col(TeamMembership.user_id) == user_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if membership is None:
            raise APIError(
                status_code=404,
                code="USER_NOT_FOUND",
                message="The team membership does not exist.",
            )
        membership_id = membership.id
        session.delete(membership)
        team.version += 1
        session.add(team)
        session.flush()
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="TEAM_MEMBER_CHANGED",
                entity_type="TEAM_MEMBERSHIP",
                entity_id=membership_id,
                entity_key={
                    "team_id": str(team.id),
                    "user_id": str(user_id),
                },
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={"changed_fields": ["membership_removed"]},
            )
        )
        result = TeamMembershipMutationResponse(
            membership=None,
            removed_user_id=user_id,
            team_version=team.version,
        )
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="REMOVE_TEAM_MEMBER",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=result.model_dump(mode="json"),
            resource_type="TEAM_MEMBERSHIP",
            resource_id=membership_id,
        )
        return result
