"""governance.common：R3 从原 Service 按用例拆分。"""

import base64
import binascii
import hashlib
import json
import uuid
from datetime import datetime

from sqlalchemy import func
from sqlmodel import Session, col, select

from app.core.errors import APIError
from app.models.common import ROLE_CODES
from app.models.identity import User, UserRole
from app.models.teams import Team, TeamMembership
from app.schemas.identity import (
    UserPublic,
    UserSummary,
)
from app.schemas.teams import (
    TeamMembershipPublic,
    TeamPublic,
)


def _user_public(*, session: Session, user: User) -> UserPublic:
    stored_roles = set(
        session.exec(
            select(UserRole.role_code).where(col(UserRole.user_id) == user.id)
        ).all()
    )
    roles = [role for role in ROLE_CODES if role in stored_roles]
    return UserPublic.model_validate(user, update={"roles": roles})


def _admin_lock_id() -> int:
    digest = hashlib.sha256(b"governance:last-active-admin").digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def _acquire_admin_lock(session: Session) -> None:
    session.exec(select(func.pg_advisory_xact_lock(_admin_lock_id()))).one()


def _has_admin_role(session: Session, user_id: uuid.UUID) -> bool:
    return (
        session.exec(
            select(UserRole.id).where(
                col(UserRole.user_id) == user_id,
                col(UserRole.role_code) == "ADMIN",
            )
        ).first()
        is not None
    )


def _active_admin_count(session: Session) -> int:
    return int(
        session.exec(
            select(func.count())
            .select_from(User)
            .join(UserRole, col(UserRole.user_id) == col(User.id))
            .where(
                col(User.is_active).is_(True),
                col(UserRole.role_code) == "ADMIN",
            )
        ).one()
    )


def _user_cursor(*, user: User, filters: dict[str, object]) -> str:
    payload = json.dumps(
        {
            "filters": filters,
            "created_at": user.created_at.isoformat() if user.created_at else None,
            "id": str(user.id),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_user_cursor(
    *, cursor: str, filters: dict[str, object]
) -> tuple[datetime, uuid.UUID]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if payload["filters"] != filters or payload["created_at"] is None:
            raise ValueError("cursor is bound to another query")
        date_value = datetime.fromisoformat(payload["created_at"])
        return date_value, uuid.UUID(payload["id"])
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


def _team_public(team: Team) -> TeamPublic:
    return TeamPublic.model_validate(team)


def _membership_public(
    *, session: Session, membership: TeamMembership
) -> TeamMembershipPublic:
    user = session.get(User, membership.user_id)
    if user is None:
        raise RuntimeError("membership user is missing")
    return TeamMembershipPublic(
        id=membership.id,
        user=UserSummary.model_validate(user),
        is_available=membership.is_available,
        last_assigned_at=membership.last_assigned_at,
        joined_at=membership.joined_at,
    )


def _membership_cursor(
    *, membership: TeamMembership, team_id: uuid.UUID, is_available: bool | None
) -> str:
    payload = json.dumps(
        {
            "team_id": str(team_id),
            "is_available": is_available,
            "joined_at": membership.joined_at.isoformat(),
            "id": str(membership.id),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_membership_cursor(
    *, cursor: str, team_id: uuid.UUID, is_available: bool | None
) -> tuple[datetime, uuid.UUID]:
    try:
        payload = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if (
            payload["team_id"] != str(team_id)
            or payload["is_available"] != is_available
        ):
            raise ValueError("cursor is bound to another query")
        return datetime.fromisoformat(payload["joined_at"]), uuid.UUID(payload["id"])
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
