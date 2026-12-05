"""F4 Outbox claim、确认、退避、死信和重放验收。"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session

from app.application.messaging.outbox import (
    claim_outbox_events,
    mark_outbox_delivered,
    mark_outbox_failed,
    replay_outbox_dead_letter,
)
from app.core.db import engine
from app.models.messaging import OutboxEvent


def _session_factory() -> Session:
    return Session(engine)


def _add_event(*, key: str, available_at: datetime) -> OutboxEvent:
    with Session(engine) as session:
        event = OutboxEvent(
            event_type="ASSIGNMENT_RECEIVED",
            aggregate_type="ASSIGNMENT",
            aggregate_id=uuid.uuid4(),
            dedup_key=key,
            payload={"notification_id": str(uuid.uuid4())},
            available_at=available_at,
        )
        session.add(event)
        session.commit()
        session.refresh(event)
        return event


@pytest.mark.usefixtures("clean_db")
def test_f4_claim_sets_lease_and_attempts_then_reclaims_after_expiry() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    event = _add_event(key="claim-lease", available_at=now)

    first = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-a",
        now=now,
        lease_seconds=300,
        batch_size=10,
        max_attempts=5,
    )
    assert [claim.id for claim in first] == [event.id]
    assert first[0].attempts == 1
    assert first[0].claim_token.startswith("worker-a:")

    blocked = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-b",
        now=now + timedelta(seconds=299),
        lease_seconds=300,
        batch_size=10,
        max_attempts=5,
    )
    assert blocked == []

    reclaimed = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-b",
        now=now + timedelta(seconds=300),
        lease_seconds=300,
        batch_size=10,
        max_attempts=5,
    )
    assert [claim.id for claim in reclaimed] == [event.id]
    assert reclaimed[0].attempts == 2
    assert reclaimed[0].claim_token != first[0].claim_token


@pytest.mark.usefixtures("clean_db")
def test_f4_concurrent_workers_claim_one_event_once() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    event = _add_event(key="claim-concurrent", available_at=now)

    def claim(worker_id: str):
        return claim_outbox_events(
            session_factory=_session_factory,
            worker_id=worker_id,
            now=now,
            lease_seconds=300,
            batch_size=1,
            max_attempts=5,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, ("worker-a", "worker-b")))

    claimed = [item for result in results for item in result]
    assert [item.id for item in claimed] == [event.id]


@pytest.mark.usefixtures("clean_db")
def test_f4_delivery_confirmation_requires_current_claim() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    _add_event(key="delivery-confirmation", available_at=now)
    claim = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-a",
        now=now,
        lease_seconds=300,
        batch_size=1,
        max_attempts=5,
    )[0]

    assert (
        mark_outbox_delivered(
            session_factory=_session_factory,
            event_id=claim.id,
            claim_token="stale-token",
            now=now + timedelta(seconds=5),
        )
        is False
    )
    assert mark_outbox_delivered(
        session_factory=_session_factory,
        event_id=claim.id,
        claim_token=claim.claim_token,
        now=now + timedelta(seconds=5),
    )

    with Session(engine) as session:
        event = session.get(OutboxEvent, claim.id)
        assert event is not None
        assert event.status == "DELIVERED"
        assert event.delivered_at == now + timedelta(seconds=5)
        assert event.locked_at is None
        assert event.locked_by is None


@pytest.mark.usefixtures("clean_db")
def test_f4_failure_backs_off_then_dead_letters() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    _add_event(key="failure-backoff", available_at=now)
    first = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-a",
        now=now,
        lease_seconds=300,
        batch_size=1,
        max_attempts=2,
    )[0]

    status = mark_outbox_failed(
        session_factory=_session_factory,
        event_id=first.id,
        claim_token=first.claim_token,
        error_code="SMTP_UNAVAILABLE",
        now=now,
        max_attempts=2,
        backoff_base_seconds=30,
        backoff_max_seconds=600,
    )
    assert status == "PENDING"

    with Session(engine) as session:
        event = session.get(OutboxEvent, first.id)
        assert event is not None
        assert event.attempts == 1
        assert event.available_at == now + timedelta(seconds=30)
        assert event.last_error == "SMTP_UNAVAILABLE"
        assert event.locked_at is None

    second = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-b",
        now=now + timedelta(seconds=30),
        lease_seconds=300,
        batch_size=1,
        max_attempts=2,
    )[0]
    status = mark_outbox_failed(
        session_factory=_session_factory,
        event_id=second.id,
        claim_token=second.claim_token,
        error_code="SMTP_AUTH_FAILED",
        now=now + timedelta(seconds=30),
        max_attempts=2,
        backoff_base_seconds=30,
        backoff_max_seconds=600,
    )
    assert status == "DEAD_LETTER"

    with Session(engine) as session:
        event = session.get(OutboxEvent, first.id)
        assert event is not None
        assert event.status == "DEAD_LETTER"
        assert event.attempts == 2
        assert event.dead_lettered_at == now + timedelta(seconds=30)
        assert event.last_error == "SMTP_AUTH_FAILED"


@pytest.mark.usefixtures("clean_db")
def test_f4_dead_letter_replay_returns_event_to_pending() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    event = _add_event(key="replay-dead", available_at=now)
    claim = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-a",
        now=now,
        lease_seconds=300,
        batch_size=1,
        max_attempts=1,
    )[0]
    mark_outbox_failed(
        session_factory=_session_factory,
        event_id=claim.id,
        claim_token=claim.claim_token,
        error_code="SMTP_FAILED",
        now=now,
        max_attempts=1,
        backoff_base_seconds=30,
        backoff_max_seconds=600,
    )

    assert replay_outbox_dead_letter(
        session_factory=_session_factory,
        event_id=event.id,
        now=now + timedelta(minutes=5),
    )
    with Session(engine) as session:
        replayed = session.get(OutboxEvent, event.id)
        assert replayed is not None
        assert replayed.status == "PENDING"
        assert replayed.attempts == 0
        assert replayed.available_at == now + timedelta(minutes=5)
        assert replayed.locked_at is None
        assert replayed.locked_by is None
        assert replayed.dead_lettered_at is None
        assert replayed.last_error is None

    claims = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-b",
        now=now + timedelta(minutes=5),
        lease_seconds=300,
        batch_size=1,
        max_attempts=5,
    )
    assert [item.id for item in claims] == [event.id]
