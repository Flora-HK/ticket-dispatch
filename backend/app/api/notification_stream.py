"""SSE 通知传输层：短会话轮询、事件编码和心跳。"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from app.application.activity.notifications import (
    NotificationStreamRecord,
    read_notification_stream_batch,
    resolve_notification_stream_position,
)
from app.application.context import ActorContext
from app.core.config import settings
from app.core.db import engine

logger = logging.getLogger(__name__)


def open_notification_stream_position(
    *,
    actor: ActorContext,
    last_event_id: str | None,
) -> int:
    with Session(engine) as session:
        return resolve_notification_stream_position(
            session=session,
            actor=actor,
            last_event_id=last_event_id,
        )


def _poll_notification_stream(
    *,
    actor: ActorContext,
    after_position: int,
) -> list[NotificationStreamRecord]:
    with Session(engine) as session:
        return read_notification_stream_batch(
            session=session,
            actor=actor,
            after_position=after_position,
            limit=settings.SSE_BATCH_SIZE,
        )


def _encode_event(record: NotificationStreamRecord) -> str:
    data = json.dumps(
        record.notification.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return (
        "event: notification\n"
        f"id: {record.notification.id}\n"
        f"data: {data}\n\n"
    )


def _heartbeat_comment() -> str:
    return f": heartbeat {time.time():.3f}\n\n"


async def notification_event_stream(
    *,
    request: Request,
    actor: ActorContext,
    after_position: int,
) -> AsyncIterator[str]:
    """轮询持久通知并在取消时结束，不在连接期间保留数据库资源。"""

    last_output_at = time.monotonic()
    try:
        yield f": connected {uuid.uuid4()}\n\n"
        while True:
            if await request.is_disconnected():
                break
            try:
                records = await run_in_threadpool(
                    _poll_notification_stream,
                    actor=actor,
                    after_position=after_position,
                )
            except SQLAlchemyError:
                logger.warning("notification_stream_database_unavailable")
                break
            if records:
                for record in records:
                    yield _encode_event(record)
                    after_position = record.position
                last_output_at = time.monotonic()
                continue

            now = time.monotonic()
            heartbeat_due_in = (
                settings.SSE_HEARTBEAT_SECONDS - (now - last_output_at)
            )
            if heartbeat_due_in <= 0:
                yield _heartbeat_comment()
                last_output_at = now
                continue
            await asyncio.sleep(
                min(settings.SSE_POLL_INTERVAL_SECONDS, heartbeat_due_in)
            )
    except asyncio.CancelledError:
        raise

