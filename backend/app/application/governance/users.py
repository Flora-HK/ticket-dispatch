"""governance.users：R3 从原 Service 按用例拆分。"""

import uuid

from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.governance.common import (
    _acquire_admin_lock,
    _active_admin_count,
    _decode_user_cursor,
    _has_admin_role,
    _user_cursor,
    _user_public,
)
from app.application.idempotency import (
    begin_idempotent_command,
    finish_idempotent_command,
)
from app.core.errors import APIError
from app.core.security import get_password_hash, verify_password
from app.models.activity import AuditLog
from app.models.common import ROLE_CODES
from app.models.identity import User, UserRole
from app.schemas.identity import (
    UserAdminUpdateRequest,
    UserCreateRequest,
    UserPage,
    UserPublic,
    UserSelfUpdateRequest,
)


def list_users(
    *,
    session: Session,
    is_active: bool | None,
    role: str | None,
    cursor: str | None,
    limit: int,
) -> UserPage:
    """Admin 用户列表使用稳定键集分页，筛选条件绑定游标。"""

    if role is not None and role not in ROLE_CODES:
        raise APIError(
            status_code=422,
            code="VALIDATION_ERROR",
            message="The role filter is invalid.",
        )
    filters: dict[str, object] = {"is_active": is_active, "role": role}
    statement = select(User)
    if role is not None:
        statement = statement.join(
            UserRole, col(UserRole.user_id) == col(User.id)
        ).where(col(UserRole.role_code) == role)
    if is_active is not None:
        statement = statement.where(col(User.is_active) == is_active)
    if cursor is not None:
        created_at, user_id = _decode_user_cursor(cursor=cursor, filters=filters)
        statement = statement.where(
            (col(User.created_at) < created_at)
            | ((col(User.created_at) == created_at) & (col(User.id) < user_id))
        )
    statement = statement.order_by(
        col(User.created_at).desc(),
        col(User.id).desc(),
    ).limit(limit + 1)
    rows = list(session.exec(statement).all())
    has_more = len(rows) > limit
    page = rows[:limit]
    return UserPage(
        items=[_user_public(session=session, user=user) for user in page],
        next_cursor=(
            _user_cursor(user=page[-1], filters=filters) if has_more and page else None
        ),
    )


def read_user(*, session: Session, user_id: uuid.UUID) -> UserPublic:
    user = session.get(User, user_id)
    if user is None:
        raise APIError(
            status_code=404,
            code="USER_NOT_FOUND",
            message="The user does not exist.",
        )
    return _user_public(session=session, user=user)


def create_managed_user(
    *,
    session: Session,
    actor: ActorContext,
    idempotency_key: str,
    user_in: UserCreateRequest,
) -> UserPublic:
    payload = user_in.model_dump(mode="json")
    payload["password"] = user_in.password.get_secret_value()
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CREATE_USER",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return UserPublic.model_validate(reservation.replay.body)
        if session.exec(
            select(User.id).where(col(User.email) == str(user_in.email))
        ).first():
            raise APIError(
                status_code=409,
                code="EMAIL_ALREADY_EXISTS",
                message="The email address is already in use.",
            )
        user = User(
            email=user_in.email,
            full_name=user_in.full_name,
            hashed_password=get_password_hash(user_in.password.get_secret_value()),
        )
        session.add(user)
        session.flush()
        for role in dict.fromkeys(user_in.roles):
            role_row = UserRole(user_id=user.id, role_code=role)
            session.add(role_row)
            session.flush()
            session.add(
                AuditLog(
                    actor_user_id=actor.user_id,
                    actor_type="USER",
                    action="USER_ROLES_CHANGED",
                    entity_type="USER_ROLE",
                    entity_id=role_row.id,
                    entity_key={
                        "user_id": str(user.id),
                        "role_code": role,
                    },
                    outcome="SUCCESS",
                    request_id=uuid.UUID(actor.request_id),
                    idempotency_key=idempotency_key,
                    detail={"role_codes": list(dict.fromkeys(user_in.roles))},
                )
            )
        result = _user_public(session=session, user=user)
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="CREATE_USER",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=201,
            response_body=response_body,
            resource_type="USER",
            resource_id=user.id,
        )
        return result


def admin_update_user(
    *,
    session: Session,
    actor: ActorContext,
    user_id: uuid.UUID,
    idempotency_key: str,
    user_in: UserAdminUpdateRequest,
) -> UserPublic:
    """管理员账号修改先取全局治理锁，再锁 User 并保护最后一名 Admin。"""

    payload = user_in.model_dump(mode="json", exclude_unset=True)
    if user_in.password is not None:
        payload["password"] = user_in.password.get_secret_value()
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="ADMIN_UPDATE_USER",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return UserPublic.model_validate(reservation.replay.body)
        _acquire_admin_lock(session)
        user = session.exec(
            select(User)
            .where(col(User.id) == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if user is None:
            raise APIError(
                status_code=404,
                code="USER_NOT_FOUND",
                message="The user does not exist.",
            )
        if user.version != user_in.expected_user_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The user has changed. Reload and try again.",
                details={
                    "expected_user_version": user_in.expected_user_version,
                    "actual_user_version": user.version,
                },
            )
        if user_in.email is not None:
            existing = session.exec(
                select(User).where(col(User.email) == str(user_in.email))
            ).first()
            if existing is not None and existing.id != user.id:
                raise APIError(
                    status_code=409,
                    code="EMAIL_ALREADY_EXISTS",
                    message="The email address is already in use.",
                )
        next_active = (
            user_in.is_active if user_in.is_active is not None else user.is_active
        )
        if (
            user.is_active
            and not next_active
            and _has_admin_role(session, user.id)
            and _active_admin_count(session) <= 1
        ):
            raise APIError(
                status_code=409,
                code="LAST_ADMIN_REQUIRED",
                message="The last active administrator cannot be disabled.",
            )

        status_changed = next_active != user.is_active
        password_changed = (
            user_in.password is not None
            and not verify_password(
                user_in.password.get_secret_value(),
                user.hashed_password,
            )[0]
        )
        updates: dict[str, object] = {}
        for field in ("email", "full_name", "is_active"):
            value = getattr(user_in, field)
            if value is not None:
                updates[field] = value
        if user_in.password is not None:
            updates["hashed_password"] = get_password_hash(
                user_in.password.get_secret_value()
            )
        user.sqlmodel_update(updates)
        user.version += 1
        if status_changed or password_changed:
            # 启停和登录凭据变化统一撤销旧 Token；同一事务只递增一次。
            user.auth_version += 1
        session.add(user)
        session.flush()
        result = _user_public(session=session, user=user)
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="USER_STATUS_CHANGED",
                entity_type="USER",
                entity_id=user.id,
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={"changed_fields": sorted(updates)},
            )
        )
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="ADMIN_UPDATE_USER",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="USER",
            resource_id=user.id,
        )
        return result


def update_current_user(
    *,
    session: Session,
    actor: ActorContext,
    idempotency_key: str,
    user_in: UserSelfUpdateRequest,
) -> UserPublic:
    """本人资料修改使用用户版本、行锁、幂等记录和追加审计。"""

    payload = user_in.model_dump(mode="json", exclude_unset=True)
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="UPDATE_SELF",
            idempotency_key=idempotency_key,
            payload=payload,
        )
        if reservation.replay is not None:
            return UserPublic.model_validate(reservation.replay.body)

        user = session.exec(
            select(User)
            .where(col(User.id) == actor.user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()
        if user.version != user_in.expected_user_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The user has changed. Reload and try again.",
                details={
                    "expected_user_version": user_in.expected_user_version,
                    "actual_user_version": user.version,
                },
            )
        if user_in.email is not None:
            existing = session.exec(
                select(User).where(col(User.email) == str(user_in.email))
            ).first()
            if existing is not None and existing.id != user.id:
                raise APIError(
                    status_code=409,
                    code="EMAIL_ALREADY_EXISTS",
                    message="The email address is already in use.",
                )

        updates = user_in.model_dump(
            mode="json",
            exclude={"expected_user_version"},
            exclude_none=True,
        )
        user.sqlmodel_update(updates)
        user.version += 1
        session.add(user)
        session.flush()
        result = _user_public(session=session, user=user)
        session.add(
            AuditLog(
                actor_user_id=actor.user_id,
                actor_type="USER",
                action="USER_STATUS_CHANGED",
                entity_type="USER",
                entity_id=user.id,
                before_state=None,
                after_state=None,
                outcome="SUCCESS",
                request_id=uuid.UUID(actor.request_id),
                idempotency_key=idempotency_key,
                detail={"changed_fields": sorted(updates)},
            )
        )
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="UPDATE_SELF",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="USER",
            resource_id=user.id,
        )
        return result
