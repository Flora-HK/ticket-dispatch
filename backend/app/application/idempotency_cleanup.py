"""过期幂等记录的独立维护用例。"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, select
from sqlmodel import Session, col

from app.models.idempotency import IdempotencyRecord


@dataclass(frozen=True, slots=True)
class IdempotencyCleanupResult:
    """单次清理任务的可观测结果。"""

    deleted_count: int
    batches: int
    limit_reached: bool


def _delete_expired_batch(
    *,
    session: Session,
    cutoff: datetime,
    batch_size: int,
) -> int:
    """锁定并删除一批过期记录；被其他事务锁定的行直接跳过。"""

    candidate_ids = (
        select(col(IdempotencyRecord.id))
        .where(col(IdempotencyRecord.expires_at) <= cutoff)
        .order_by(
            col(IdempotencyRecord.expires_at).asc(),
            col(IdempotencyRecord.id).asc(),
        )
        .with_for_update(skip_locked=True)
        .limit(batch_size)
    )
    statement = (
        delete(IdempotencyRecord)
        .where(col(IdempotencyRecord.id).in_(candidate_ids))
        .returning(col(IdempotencyRecord.id))
    )
    deleted_ids = session.connection().execute(statement).scalars().all()
    return len(deleted_ids)


def cleanup_expired_idempotency(
    *,
    session_factory: Callable[[], Session],
    cutoff: datetime,
    batch_size: int,
    max_batches: int,
) -> IdempotencyCleanupResult:
    """按固定 cutoff 分批删除过期记录，每批使用独立事务。"""

    if cutoff.tzinfo is None:
        raise ValueError("cutoff must be timezone-aware")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    if max_batches < 1:
        raise ValueError("max_batches must be positive")

    deleted_count = 0
    batches = 0
    limit_reached = False
    while batches < max_batches:
        with session_factory() as session:
            with session.begin():
                deleted = _delete_expired_batch(
                    session=session,
                    cutoff=cutoff,
                    batch_size=batch_size,
                )
        batches += 1
        deleted_count += deleted
        if deleted < batch_size:
            break
    else:
        limit_reached = True

    return IdempotencyCleanupResult(
        deleted_count=deleted_count,
        batches=batches,
        limit_reached=limit_reached,
    )
