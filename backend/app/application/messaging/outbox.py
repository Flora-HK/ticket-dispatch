"""Outbox 事件的领取、确认、重试与人工重放。"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import or_
from sqlmodel import Session, col, select

from app.models.messaging import OutboxEvent

type OutboxFailureResult = Literal["PENDING", "DEAD_LETTER", "CLAIM_LOST"]


@dataclass(frozen=True, slots=True)
class OutboxClaim:
    """一次 Worker 领取；token 用于阻止旧 claim 覆盖最终结果。"""

    id: uuid.UUID
    event_type: str
    aggregate_id: uuid.UUID
    payload: dict[str, Any]
    attempts: int
    claim_token: str


@dataclass(frozen=True, slots=True)
class DeadLetterEvent:
    id: uuid.UUID
    event_type: str
    aggregate_id: uuid.UUID
    attempts: int
    last_error: str
    dead_lettered_at: datetime


def _validate_positive(name: str, value: int) -> None:
    if value < 1:
        raise ValueError(f"{name} must be positive")


def claim_outbox_events(
    *,
    session_factory: Callable[[], Session],
    worker_id: str,
    now: datetime,
    lease_seconds: int,
    batch_size: int,
    max_attempts: int,
) -> list[OutboxClaim]:
    """领取到期且未超过重试上限的事件，并在提交前写入租约。"""

    _validate_positive("lease_seconds", lease_seconds)
    _validate_positive("batch_size", batch_size)
    _validate_positive("max_attempts", max_attempts)
    lease_cutoff = now - timedelta(seconds=lease_seconds)

    claims: list[OutboxClaim] = []
    with session_factory() as session:
        with session.begin():
            events = session.exec(
                select(OutboxEvent)
                .where(
                    col(OutboxEvent.status) == "PENDING",
                    col(OutboxEvent.available_at) <= now,
                    or_(
                        col(OutboxEvent.locked_at).is_(None),
                        col(OutboxEvent.locked_at) <= lease_cutoff,
                    ),
                )
                .order_by(
                    col(OutboxEvent.available_at).asc(),
                    col(OutboxEvent.id).asc(),
                )
                .with_for_update(skip_locked=True)
                .limit(batch_size)
                .execution_options(populate_existing=True)
            ).all()
            for event in events:
                if event.attempts >= max_attempts:
                    event.status = "DEAD_LETTER"
                    event.last_error = "OUTBOX_ATTEMPTS_EXHAUSTED"
                    event.dead_lettered_at = now
                    event.locked_at = None
                    event.locked_by = None
                    session.add(event)
                    continue

                claim_token = f"{worker_id}:{uuid.uuid4()}"
                event.attempts += 1
                event.locked_at = now
                event.locked_by = claim_token
                session.add(event)
                claims.append(
                    OutboxClaim(
                        id=event.id,
                        event_type=event.event_type,
                        aggregate_id=event.aggregate_id,
                        payload=dict(event.payload),
                        attempts=event.attempts,
                        claim_token=claim_token,
                    )
                )
            session.flush()
    return claims


def mark_outbox_delivered(
    *,
    session_factory: Callable[[], Session],
    event_id: uuid.UUID,
    claim_token: str,
    now: datetime,
) -> bool:
    """仅允许当前 claim 将事件标记为成功。"""

    with session_factory() as session:
        with session.begin():
            event = session.exec(
                select(OutboxEvent)
                .where(
                    col(OutboxEvent.id) == event_id,
                    col(OutboxEvent.status) == "PENDING",
                    col(OutboxEvent.locked_by) == claim_token,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).first()
            if event is None:
                return False
            event.status = "DELIVERED"
            event.delivered_at = now
            event.locked_at = None
            event.locked_by = None
            event.last_error = None
            session.add(event)
            return True


def mark_outbox_failed(
    *,
    session_factory: Callable[[], Session],
    event_id: uuid.UUID,
    claim_token: str,
    error_code: str,
    now: datetime,
    max_attempts: int,
    backoff_base_seconds: int,
    backoff_max_seconds: int,
) -> OutboxFailureResult:
    """记录失败并按指数退避重试，达到上限后进入死信。"""

    _validate_positive("max_attempts", max_attempts)
    _validate_positive("backoff_base_seconds", backoff_base_seconds)
    _validate_positive("backoff_max_seconds", backoff_max_seconds)

    with session_factory() as session:
        with session.begin():
            event = session.exec(
                select(OutboxEvent)
                .where(
                    col(OutboxEvent.id) == event_id,
                    col(OutboxEvent.status) == "PENDING",
                    col(OutboxEvent.locked_by) == claim_token,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).first()
            if event is None:
                return "CLAIM_LOST"

            event.last_error = error_code
            event.locked_at = None
            event.locked_by = None
            if event.attempts >= max_attempts:
                event.status = "DEAD_LETTER"
                event.dead_lettered_at = now
                result: OutboxFailureResult = "DEAD_LETTER"
            else:
                backoff_seconds = min(
                    backoff_base_seconds * (2 ** max(event.attempts - 1, 0)),
                    backoff_max_seconds,
                )
                event.available_at = now + timedelta(seconds=backoff_seconds)
                result = "PENDING"
            session.add(event)
            return result


def replay_outbox_dead_letter(
    *,
    session_factory: Callable[[], Session],
    event_id: uuid.UUID,
    now: datetime,
) -> bool:
    """将死信事件重置为可领取状态。"""

    with session_factory() as session:
        with session.begin():
            event = session.exec(
                select(OutboxEvent)
                .where(
                    col(OutboxEvent.id) == event_id,
                    col(OutboxEvent.status) == "DEAD_LETTER",
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            ).first()
            if event is None:
                return False
            event.status = "PENDING"
            event.attempts = 0
            event.available_at = now
            event.locked_at = None
            event.locked_by = None
            event.last_error = None
            event.dead_lettered_at = None
            session.add(event)
            return True


def list_outbox_dead_letters(
    *,
    session_factory: Callable[[], Session],
    limit: int,
) -> list[DeadLetterEvent]:
    """返回不含 payload 的死信可观测摘要。"""

    _validate_positive("limit", limit)
    with session_factory() as session:
        events = session.exec(
            select(OutboxEvent)
            .where(col(OutboxEvent.status) == "DEAD_LETTER")
            .order_by(
                col(OutboxEvent.dead_lettered_at).desc(),
                col(OutboxEvent.id).desc(),
            )
            .limit(limit)
        ).all()
    return [
        DeadLetterEvent(
            id=event.id,
            event_type=event.event_type,
            aggregate_id=event.aggregate_id,
            attempts=event.attempts,
            last_error=event.last_error or "",
            dead_lettered_at=event.dead_lettered_at or event.created_at,
        )
        for event in events
    ]
