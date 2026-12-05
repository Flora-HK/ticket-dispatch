from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.security import OAuth2PasswordRequestForm

from app.api.deps import LoginRateLimiterDep, SessionDep
from app.api.openapi import LOGIN_ERROR_RESPONSES
from app.application.client_address import resolve_client_ip
from app.application.identity import authenticate_user
from app.core import security
from app.core.config import settings
from app.core.errors import APIError
from app.schemas.auth import TokenResponse

router = APIRouter(tags=["auth"])


@router.post(
    "/login/access-token",
    response_model=TokenResponse,
    responses=LOGIN_ERROR_RESPONSES,
)
def login_access_token(
    request: Request,
    session: SessionDep,
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    rate_limiter: LoginRateLimiterDep,
) -> TokenResponse:
    """OAuth2 密码登录只签发短期访问令牌，权限仍从数据库实时加载。"""

    request_id = str(getattr(request.state, "request_id", ""))
    client_ip = resolve_client_ip(
        peer_host=request.client.host if request.client else None,
        forwarded_for=request.headers.get("X-Forwarded-For"),
        trusted_proxy_cidrs=settings.TRUSTED_PROXY_CIDRS,
    )
    rate_decision = rate_limiter.reserve_attempt(
        ip=client_ip,
        account=form_data.username,
        request_id=request_id,
    )
    if rate_decision.limited:
        raise APIError(
            status_code=429,
            code="RATE_LIMITED",
            message="Too many authentication attempts. Retry later.",
            headers={"Retry-After": str(rate_decision.retry_after_seconds)},
        )

    try:
        user = authenticate_user(
            session=session,
            email=form_data.username,
            password=form_data.password,
        )
    except Exception:
        rate_limiter.release_pending(form_data.username, request_id=request_id)
        raise
    if not user:
        rate_limiter.record_failure(form_data.username, request_id=request_id)
        raise APIError(
            status_code=401,
            code="INVALID_CREDENTIALS",
            message="The email or password is incorrect.",
        )
    if not user.is_active:
        rate_limiter.record_failure(form_data.username, request_id=request_id)
        raise APIError(
            status_code=403,
            code="INACTIVE_USER",
            message="The user account is inactive.",
        )
    rate_limiter.clear_failures(form_data.username, request_id=request_id)
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return TokenResponse(
        access_token=security.create_access_token(
            user.id,
            expires_delta=access_token_expires,
            auth_version=user.auth_version,
        )
    )
