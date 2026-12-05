"""F3 过期幂等记录的批次清理验收。"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func
from sqlmodel import Session, select

from app.application import identity, organization
from app.application.idempotency_cleanup import cleanup_expired_idempotency
from app.core.db import engine
from app.models.activity import AuditLog, Notification
from app.models.assignments import Assignment
from app.models.common import IDEMPOTENCY_RETENTION
from app.models.idempotency import IdempotencyRecord
from app.models.identity import User
from app.models.tickets import Ticket
from app.schemas.identity import UserCreate


def _session_factory() -> Session:
    return Session(engine)


def _create_user(session: Session, email: str = "f3-cleanup@example.com") -> User:
    return identity.create_user(
        session=session,
        user_create=UserCreate(email=email, password="f3-test-password"),
    )


def _idempotency_record(
    *,
    actor: User,
    key: str,
    expires_at: datetime,
) -> IdempotencyRecord:
    return IdempotencyRecord(
        actor_user_id=actor.id,
        command_scope="F3_CLEANUP_TEST",
        idempotency_key=key,
        request_hash="a" * 64,
        response_status=201,
        response_body={"key": key},
        created_at=expires_at - IDEMPOTENCY_RETENTION,
        expires_at=expires_at,
    )


def _add_expired_records(
    *,
    session: Session,
    actor: User,
    cutoff: datetime,
    count: int,
) -> list[IdempotencyRecord]:
    records = [
        _idempotency_record(
            actor=actor,
            key=f"expired-{index}",
            expires_at=cutoff - timedelta(days=1),
        )
        for index in range(count)
    ]
    session.add_all(records)
    session.commit()
    return records


def _remaining_keys() -> set[str]:
    with Session(engine) as session:
        return set(
            session.exec(
                select(IdempotencyRecord.idempotency_key)
            ).all()
        )


def test_f3_cleanup_deletes_records_at_or_before_cutoff(clean_db: Session) -> None:
    actor = _create_user(clean_db)
    cutoff = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    records = [
        _idempotency_record(
            actor=actor,
            key="expired-before",
            expires_at=cutoff - timedelta(microseconds=1),
        ),
        _idempotency_record(
            actor=actor,
            key="expired-at-cutoff",
            expires_at=cutoff,
        ),
        _idempotency_record(
            actor=actor,
            key="retained-after",
            expires_at=cutoff + timedelta(microseconds=1),
        ),
    ]
    clean_db.add_all(records)
    clean_db.commit()

    result = cleanup_expired_idempotency(
        session_factory=_session_factory,
        cutoff=cutoff,
        batch_size=10,
        max_batches=10,
    )

    assert result.deleted_count == 2
    assert result.batches == 1
    assert result.limit_reached is False
    assert _remaining_keys() == {"retained-after"}


def test_f3_cleanup_respects_batch_and_run_limits(clean_db: Session) -> None:
    actor = _create_user(clean_db)
    cutoff = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    _add_expired_records(session=clean_db, actor=actor, cutoff=cutoff, count=7)

    first = cleanup_expired_idempotency(
        session_factory=_session_factory,
        cutoff=cutoff,
        batch_size=3,
        max_batches=1,
    )
    assert first.deleted_count == 3
    assert first.batches == 1
    assert first.limit_reached is True
    assert len(_remaining_keys()) == 4

    second = cleanup_expired_idempotency(
        session_factory=_session_factory,
        cutoff=cutoff,
        batch_size=3,
        max_batches=10,
    )
    assert second.deleted_count == 4
    assert second.batches == 2
    assert second.limit_reached is False
    assert _remaining_keys() == set()


def test_f3_cleanup_skips_locked_records_and_rerun_removes_them(
    clean_db: Session,
) -> None:
    actor = _create_user(clean_db)
    cutoff = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    _add_expired_records(session=clean_db, actor=actor, cutoff=cutoff, count=3)

    with Session(engine) as lock_session:
        locked = lock_session.exec(
            select(IdempotencyRecord)
            .where(IdempotencyRecord.idempotency_key == "expired-0")
            .with_for_update()
        ).one()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                cleanup_expired_idempotency,
                session_factory=_session_factory,
                cutoff=cutoff,
                batch_size=10,
                max_batches=10,
            )
            try:
                first = future.result(timeout=2)
            finally:
                lock_session.rollback()

        assert first.deleted_count == 2
        assert locked.idempotency_key in _remaining_keys()

    second = cleanup_expired_idempotency(
        session_factory=_session_factory,
        cutoff=cutoff,
        batch_size=10,
        max_batches=10,
    )
    assert second.deleted_count == 1
    assert _remaining_keys() == set()


def test_f3_concurrent_cleaners_delete_each_expired_record_once(
    clean_db: Session,
) -> None:
    actor = _create_user(clean_db)
    cutoff = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    _add_expired_records(session=clean_db, actor=actor, cutoff=cutoff, count=40)

    def run_cleanup(_index: int):
        return cleanup_expired_idempotency(
            session_factory=_session_factory,
            cutoff=cutoff,
            batch_size=7,
            max_batches=10,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run_cleanup, range(2)))

    assert sum(result.deleted_count for result in results) == 40
    assert _remaining_keys() == set()


def test_f3_cleanup_does_not_touch_business_or_audit_rows(
    clean_db: Session,
) -> None:
    actor = _create_user(clean_db)
    handler = _create_user(clean_db, email="f3-handler@example.com")
    team = organization.create_team(session=clean_db, name="F3 清理团队")
    ticket = Ticket(
        team_id=team.id,
        submitter_id=actor.id,
        title="清理任务保护工单",
        description="清理幂等记录时不得修改此工单。",
        status="ASSIGNED",
    )
    clean_db.add(ticket)
    clean_db.flush()
    assignment = Assignment(
        ticket_id=ticket.id,
        handler_id=handler.id,
        assigned_by_id=actor.id,
        dispatch_mode="MANUAL",
        strategy_code="MANUAL",
        strategy_version="v1",
    )
    clean_db.add(assignment)
    clean_db.flush()
    clean_db.add(
        Notification(
            recipient_id=handler.id,
            ticket_id=ticket.id,
            assignment_id=assignment.id,
            notification_type="ASSIGNMENT_RECEIVED",
            payload={"title": "收到工单"},
        )
    )
    clean_db.add(
        AuditLog(
            actor_user_id=actor.id,
            actor_type="USER",
            action="TICKET_CREATED",
            entity_type="TICKET",
            entity_id=ticket.id,
            ticket_id=ticket.id,
            after_state={"status": "ASSIGNED", "version": 1},
            outcome="SUCCESS",
            request_id=uuid.uuid4(),
            detail={"changed_fields": ["status"]},
        )
    )
    cutoff = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    clean_db.add(
        _idempotency_record(
            actor=actor,
            key="business-protection-expired",
            expires_at=cutoff - timedelta(days=1),
        )
    )
    clean_db.commit()

    models = (Ticket, Assignment, Notification, AuditLog)
    before = {
        model.__name__: clean_db.exec(
            select(func.count()).select_from(model)
        ).one()
        for model in models
    }
    cleanup_expired_idempotency(
        session_factory=_session_factory,
        cutoff=cutoff,
        batch_size=10,
        max_batches=10,
    )

    with Session(engine) as session:
        after = {
            model.__name__: session.exec(
                select(func.count()).select_from(model)
            ).one()
            for model in models
        }
    assert after == before


@pytest.mark.usefixtures("clean_db")
def test_f3_cleanup_empty_table_returns_zero() -> None:
    result = cleanup_expired_idempotency(
        session_factory=_session_factory,
        cutoff=datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
        batch_size=10,
        max_batches=10,
    )

    assert result.deleted_count == 0
    assert result.batches == 1
    assert result.limit_reached is False
