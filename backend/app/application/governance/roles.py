"""governance.roles：R3 从原 Service 按用例拆分。"""

import uuid

from sqlmodel import Session, col, select

from app.application.context import ActorContext
from app.application.governance.common import (
    _acquire_admin_lock,
    _active_admin_count,
    _user_public,
)
from app.application.idempotency import (
    begin_idempotent_command,
    finish_idempotent_command,
)
from app.core.errors import APIError
from app.models.activity import AuditLog
from app.models.identity import User, UserRole
from app.schemas.identity import (
    RoleSetReplaceRequest,
    UserPublic,
)


def replace_user_roles(
    *,
    session: Session,
    actor: ActorContext,
    user_id: uuid.UUID,
    idempotency_key: str,
    roles_in: RoleSetReplaceRequest,
) -> UserPublic:
    """全量替换角色；全局 Admin 锁保证最后管理员检查不可被并发绕过。"""

    payload = roles_in.model_dump(mode="json")
    if session.in_transaction():
        session.rollback()
    with session.begin():
        reservation = begin_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="REPLACE_USER_ROLES",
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
        if user.version != roles_in.expected_user_version:
            raise APIError(
                status_code=409,
                code="STALE_VERSION",
                message="The user has changed. Reload and try again.",
                details={
                    "expected_user_version": roles_in.expected_user_version,
                    "actual_user_version": user.version,
                },
            )

        desired_roles = list(dict.fromkeys(roles_in.roles))
        current_rows = list(
            session.exec(
                select(UserRole)
                .where(col(UserRole.user_id) == user.id)
                .with_for_update()
            ).all()
        )
        current_roles = {row.role_code for row in current_rows}
        desired = set(desired_roles)
        for row in current_rows:
            if row.role_code not in desired:
                session.add(
                    AuditLog(
                        actor_user_id=actor.user_id,
                        actor_type="USER",
                        action="USER_ROLES_CHANGED",
                        entity_type="USER_ROLE",
                        entity_id=row.id,
                        entity_key={
                            "user_id": str(user.id),
                            "role_code": row.role_code,
                        },
                        outcome="SUCCESS",
                        request_id=uuid.UUID(actor.request_id),
                        idempotency_key=idempotency_key,
                        detail={"role_codes": desired_roles},
                    )
                )
                session.delete(row)
        for role in desired_roles:
            if role in current_roles:
                continue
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
                    detail={"role_codes": desired_roles},
                )
            )
        user.version += 1
        # 角色集合变化必须撤销该用户全部旧 Token；与其他治理写入同事务提交。
        user.auth_version += 1
        session.add(user)
        session.flush()
        if _active_admin_count(session) == 0:
            raise APIError(
                status_code=409,
                code="LAST_ADMIN_REQUIRED",
                message="At least one active administrator is required.",
            )
        result = _user_public(session=session, user=user)
        response_body = result.model_dump(mode="json")
        finish_idempotent_command(
            session=session,
            actor_user_id=actor.user_id,
            command_scope="REPLACE_USER_ROLES",
            idempotency_key=idempotency_key,
            reservation=reservation,
            response_status=200,
            response_body=response_body,
            resource_type="USER",
            resource_id=user.id,
        )
        return result
