import uuid
from http import HTTPStatus

import jwt
from jwt.exceptions import InvalidTokenError
from pydantic import ValidationError
from sqlmodel import Session

from app.application.context import ActorContext
from app.application.identity import get_user_roles
from app.core import security
from app.core.config import settings
from app.core.errors import APIError
from app.models.identity import User
from app.schemas.auth import TokenPayload


def resolve_actor(
    *,
    session: Session,
    token: str | None,
    request_id: str,
) -> ActorContext:
    """解析 Bearer Token、加载账号和最新角色，不依赖 FastAPI Request。"""

    if not token:
        raise APIError(
            status_code=HTTPStatus.UNAUTHORIZED,
            code="AUTH_REQUIRED",
            message="Authentication is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[security.ALGORITHM],
        )
        token_data = TokenPayload(**payload)
        if token_data.sub is None:
            raise ValueError("missing token subject")
        user_id = uuid.UUID(token_data.sub)
    except InvalidTokenError, ValidationError, TypeError, ValueError:
        raise APIError(
            status_code=HTTPStatus.UNAUTHORIZED,
            code="INVALID_TOKEN",
            message="The access token is invalid or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = session.get(User, user_id)
    if user is None:
        raise APIError(
            status_code=HTTPStatus.UNAUTHORIZED,
            code="INVALID_TOKEN",
            message="The access token is invalid or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # 发布兼容期把历史无 ver Token 视为 1；一旦发生撤销事件，版本变化会
    # 使历史 Token 与普通旧 Token 一样失效。
    token_auth_version = 1 if token_data.ver is None else token_data.ver
    if token_auth_version != user.auth_version:
        raise APIError(
            status_code=HTTPStatus.UNAUTHORIZED,
            code="INVALID_TOKEN",
            message="The access token is invalid or expired.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise APIError(
            status_code=HTTPStatus.FORBIDDEN,
            code="INACTIVE_USER",
            message="The user account is inactive.",
        )

    roles = frozenset(get_user_roles(session=session, user_id=user.id))
    return ActorContext(user=user, roles=roles, request_id=request_id)
