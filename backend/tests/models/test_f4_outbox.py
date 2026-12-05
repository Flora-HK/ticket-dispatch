"""F4 OutboxEvent 数据库约束和索引。"""

import uuid
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.models.messaging import OutboxEvent


def _event(*, dedup_key: str = "email:assignment:test") -> OutboxEvent:
    return OutboxEvent(
        event_type="ASSIGNMENT_RECEIVED",
        aggregate_type="ASSIGNMENT",
        aggregate_id=uuid.uuid4(),
        dedup_key=dedup_key,
        payload={"notification_id": str(uuid.uuid4())},
        available_at=datetime.now(UTC),
    )


def test_f4_outbox_pending_defaults_and_dedup_key_are_unique(
    clean_db: Session,
) -> None:
    first = _event()
    clean_db.add(first)
    clean_db.commit()
    clean_db.refresh(first)

    assert first.status == "PENDING"
    assert first.attempts == 0
    assert first.locked_at is None
    assert first.locked_by is None
    assert first.delivered_at is None
    assert first.dead_lettered_at is None

    clean_db.add(_event(dedup_key=first.dedup_key))
    with pytest.raises(IntegrityError, match="uq_outbox_event_dedup_key"):
        clean_db.commit()
    clean_db.rollback()


def test_f4_outbox_rejects_invalid_status_and_attempts(
    clean_db: Session,
) -> None:
    invalid_status = _event(dedup_key="invalid-status")
    invalid_status.status = "UNKNOWN"
    clean_db.add(invalid_status)
    with pytest.raises(IntegrityError, match="ck_outbox_event_status"):
        clean_db.commit()
    clean_db.rollback()

    invalid_attempts = _event(dedup_key="invalid-attempts")
    invalid_attempts.attempts = -1
    clean_db.add(invalid_attempts)
    with pytest.raises(IntegrityError, match="ck_outbox_event_attempts"):
        clean_db.commit()
    clean_db.rollback()


def test_f4_outbox_terminal_state_fields_are_consistent(
    clean_db: Session,
) -> None:
    delivered_without_time = _event(dedup_key="delivered-without-time")
    delivered_without_time.status = "DELIVERED"
    clean_db.add(delivered_without_time)
    with pytest.raises(IntegrityError, match="ck_outbox_event_terminal_fields"):
        clean_db.commit()
    clean_db.rollback()

    dead_without_time = _event(dedup_key="dead-without-time")
    dead_without_time.status = "DEAD_LETTER"
    dead_without_time.last_error = "SMTP_ERROR"
    clean_db.add(dead_without_time)
    with pytest.raises(IntegrityError, match="ck_outbox_event_terminal_fields"):
        clean_db.commit()
    clean_db.rollback()


def test_f4_outbox_pending_claim_index_exists(clean_db: Session) -> None:
    indexes = dict(
        clean_db.connection()
        .execute(
            sa.text(
                "select indexname, indexdef from pg_indexes "
                "where tablename = 'outbox_event'"
            )
        )
        .all()
    )
    assert "uq_outbox_event_dedup_key" in indexes
    assert "ix_outbox_event_pending_available" in indexes
    assert "status" in indexes["ix_outbox_event_pending_available"]
    assert "available_at" in indexes["ix_outbox_event_pending_available"]

    pending = clean_db.exec(
        select(OutboxEvent).where(OutboxEvent.status == "PENDING")
    ).all()
    assert pending == []
