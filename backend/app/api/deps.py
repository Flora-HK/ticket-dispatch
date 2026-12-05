import uuid
from collections.abc import Callable, Generator
from typing import Annotated

from fastapi import Depends, Header, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlmodel import Session

from app.application.authentication import resolve_actor
from app.application.context import ActorContext
from app.core.config import settings
from app.core.db import engine
from app.core.errors import APIError
from app.infrastructure.cache.login_rate_limit import (
    LoginRateLimiter,
    login_rate_limiter,
)
from app.models.identity import User

reusable_oauth2 = OAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_STR}/login/access-token",
    auto_error=False,
)


def get_db() -> Generator[Session]:
    with Session(engine) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_db)]
TokenDep = Annotated[str | None, Depends(reusable_oauth2)]


def get_idempotency_key(
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
    ),
) -> str:
    """写接口统一提取幂等键，并把缺失和格式错误映射为稳定业务码。"""

    if idempotency_key is None:
        raise APIError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="IDEMPOTENCY_KEY_MISSING",
            message="The Idempotency-Key header is required.",
            details={
                "fields": [
                    {
                        "loc": ["header", "Idempotency-Key"],
                        "message": "Field required",
                        "type": "missing",
                    }
                ]
            },
        )
    if not 16 <= len(idempotency_key) <= 128 or any(
        32 > ord(char) or ord(char) > 126 for char in idempotency_key
    ):
        raise APIError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code="VALIDATION_ERROR",
            message="The Idempotency-Key header is invalid.",
            details={
                "fields": [
                    {
                        "loc": ["header", "Idempotency-Key"],
                        "message": "Must contain 16 to 128 printable ASCII characters.",
                        "type": "value_error",
                    }
                ]
            },
        )
    return idempotency_key


IdempotencyKey = Annotated[str, Depends(get_idempotency_key)]


def get_current_actor(
    request: Request,
    session: SessionDep,
    token: TokenDep,
) -> ActorContext:
    """API 层只负责从 Request 提取请求标识，身份解析交给应用层。"""

    return resolve_actor(
        session=session,
        token=token,
        request_id=str(getattr(request.state, "request_id", uuid.uuid4())),
    )


CurrentActor = Annotated[ActorContext, Depends(get_current_actor)]


def get_stream_actor(
    request: Request,
    token: TokenDep,
) -> ActorContext:
    """SSE 只做连接时鉴权，返回前关闭认证 Session。"""

    with Session(engine) as session:
        return resolve_actor(
            session=session,
            token=token,
            request_id=str(getattr(request.state, "request_id", uuid.uuid4())),
        )


StreamActor = Annotated[ActorContext, Depends(get_stream_actor)]


def get_current_user(current_actor: CurrentActor) -> User:
    """兼容现有路由签名；认证和角色加载已经由 ActorContext 完成。"""

    return current_actor.user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_roles(*required_roles: str) -> Callable[[ActorContext], ActorContext]:
    """生成粗粒度角色门禁；多角色用户只要命中任一要求即可通过。"""

    def dependency(current_actor: CurrentActor) -> ActorContext:
        if not current_actor.has_any_role(required_roles):
            raise APIError(
                status_code=status.HTTP_403_FORBIDDEN,
                code="ROLE_REQUIRED",
                message="The user does not have the required role.",
            )
        return current_actor

    return dependency


def get_current_admin(current_actor: CurrentActor) -> User:
    """ADMIN 是账号、Team 和审计管理门禁的唯一权限来源。"""

    if "ADMIN" not in current_actor.roles:
        raise APIError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="ROLE_REQUIRED",
            message="The ADMIN role is required.",
        )
    return current_actor.user


CurrentAdmin = Annotated[User, Depends(get_current_admin)]


def get_login_rate_limiter() -> LoginRateLimiter:
    return login_rate_limiter


LoginRateLimiterDep = Annotated[LoginRateLimiter, Depends(get_login_rate_limiter)]


def get_current_active_superuser(current_actor: CurrentActor) -> User:
    """兼容模板旧名称；实际门禁已切换为 ADMIN 数据库角色。"""

    return get_current_admin(current_actor)
