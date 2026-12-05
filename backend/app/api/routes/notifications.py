import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.api.deps import CurrentActor, SessionDep, StreamActor
from app.api.notification_stream import (
    notification_event_stream,
    open_notification_stream_position,
)
from app.api.openapi import _error_response
from app.application.activity import read_notification, read_notification_page
from app.core.errors import APIError
from app.schemas.activity import NotificationPage, NotificationPublic

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationPage)
def read_notifications(
    session: SessionDep,
    current_actor: CurrentActor,
    notification_type: str | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    cursor: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    sort: str = "created_at:desc",
) -> NotificationPage:
    """只查询当前接收人的通知，MVP 不提供已读写入或跨用户查询。"""

    return read_notification_page(
        session=session,
        actor=current_actor,
        notification_type=notification_type,
        created_from=created_from,
        created_to=created_to,
        cursor=cursor,
        limit=limit,
        sort=sort,
    )


@router.get(
    "/stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Current user's notification event stream.",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                }
            },
        },
        422: _error_response("Last-Event-ID is invalid or not visible."),
        503: _error_response(
            "The database is unavailable before streaming starts."
        ),
    },
)
async def stream_notifications(
    request: Request,
    current_actor: StreamActor,
    last_event_id: Annotated[
        str | None,
        Header(alias="Last-Event-ID"),
    ] = None,
) -> StreamingResponse:
    """推送当前用户的新派发通知，并按 Last-Event-ID 补齐遗漏事件。"""

    try:
        after_position = await run_in_threadpool(
            open_notification_stream_position,
            actor=current_actor,
            last_event_id=last_event_id,
        )
    except SQLAlchemyError as exc:
        raise APIError(
            status_code=503,
            code="SERVICE_UNAVAILABLE",
            message="The service database is unavailable.",
        ) from exc
    headers: dict[str, Any] = {
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(
        notification_event_stream(
            request=request,
            actor=current_actor,
            after_position=after_position,
        ),
        media_type="text/event-stream",
        headers=headers,
    )


@router.get("/{notification_id}", response_model=NotificationPublic)
def read_notification_detail(
    notification_id: uuid.UUID,
    session: SessionDep,
    current_actor: CurrentActor,
) -> NotificationPublic:
    """他人通知与不存在通知统一返回 404，避免泄露通知标识存在性。"""

    return read_notification(
        session=session,
        actor=current_actor,
        notification_id=notification_id,
    )
