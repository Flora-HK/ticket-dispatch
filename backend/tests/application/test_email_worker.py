"""F4 邮件 Outbox Worker 编排验收。"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlmodel import Session

from app.application import identity, organization
from app.application.messaging.email_worker import (
    deliver_outbox_claim,
    process_outbox_batch,
)
from app.application.messaging.outbox import claim_outbox_events
from app.core.db import engine
from app.models.activity import Notification
from app.models.assignments import Assignment
from app.models.messaging import OutboxEvent
from app.models.tickets import Ticket
from app.schemas.identity import UserCreate


def _session_factory() -> Session:
    return Session(engine)


class RecordingSender:
    def __init__(self) -> None:
        self.sent: list[object] = []

    def send_assignment_received(self, content: object) -> None:
        self.sent.append(content)


class FailingSender:
    def send_assignment_received(self, content: object) -> None:
        raise RuntimeError("smtp unavailable")


def _create_pending_event() -> uuid.UUID:
    with Session(engine) as session:
        handler = identity.create_user(
            session=session,
            user_create=UserCreate(
                email="f4-worker-handler@example.com",
                password="f4-test-password",
                full_name="邮件处理人",
            ),
        )
        team = organization.create_team(session=session, name="F4 邮件团队")
        ticket = Ticket(
            team_id=team.id,
            submitter_id=handler.id,
            title="需要邮件通知",
            description="邮件中不应出现这段正文。",
            status="ASSIGNED",
        )
        session.add(ticket)
        session.flush()
        assignment = Assignment(
            ticket_id=ticket.id,
            handler_id=handler.id,
            assigned_by_id=handler.id,
            dispatch_mode="MANUAL",
            strategy_code="MANUAL",
            strategy_version="v1",
        )
        session.add(assignment)
        session.flush()
        notification = Notification(
            recipient_id=handler.id,
            ticket_id=ticket.id,
            assignment_id=assignment.id,
            notification_type="ASSIGNMENT_RECEIVED",
            payload={
                "title": "你收到一个新工单",
                "message": "工单“需要邮件通知”已派发给你。",
            },
        )
        session.add(notification)
        session.flush()
        event = OutboxEvent(
            event_type="ASSIGNMENT_RECEIVED",
            aggregate_type="ASSIGNMENT",
            aggregate_id=assignment.id,
            dedup_key=f"email:assignment:{assignment.id}:ASSIGNMENT_RECEIVED",
            payload={
                "notification_id": str(notification.id),
                "recipient_id": str(handler.id),
                "ticket_id": str(ticket.id),
            },
            available_at=datetime.now(UTC),
        )
        session.add(event)
        session.commit()
        return event.id


@pytest.mark.usefixtures("clean_db")
def test_f4_worker_sends_email_and_marks_delivered() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    event_id = _create_pending_event()
    claim = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-a",
        now=now,
        lease_seconds=300,
        batch_size=1,
        max_attempts=3,
    )[0]
    sender = RecordingSender()

    status = deliver_outbox_claim(
        claim=claim,
        session_factory=_session_factory,
        sender=sender,
        now=now,
        frontend_host="http://frontend.localhost",
        max_attempts=3,
        backoff_base_seconds=30,
        backoff_max_seconds=600,
    )

    assert status == "DELIVERED"
    assert len(sender.sent) == 1
    content = sender.sent[0]
    assert content.recipient_email == "f4-worker-handler@example.com"
    assert content.ticket_title == "需要邮件通知"
    assert content.notification_message == "工单“需要邮件通知”已派发给你。"
    assert content.ticket_url.endswith(f"/tickets/{uuid.UUID(claim.payload['ticket_id'])}")
    with Session(engine) as session:
        event = session.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "DELIVERED"
        assert event.delivered_at == now


@pytest.mark.usefixtures("clean_db")
def test_f4_worker_sender_failure_returns_event_to_retry() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    event_id = _create_pending_event()
    claim = claim_outbox_events(
        session_factory=_session_factory,
        worker_id="worker-a",
        now=now,
        lease_seconds=300,
        batch_size=1,
        max_attempts=3,
    )[0]

    status = deliver_outbox_claim(
        claim=claim,
        session_factory=_session_factory,
        sender=FailingSender(),
        now=now,
        frontend_host="http://frontend.localhost",
        max_attempts=3,
        backoff_base_seconds=30,
        backoff_max_seconds=600,
    )

    assert status == "PENDING"
    with Session(engine) as session:
        event = session.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "PENDING"
        assert event.attempts == 1
        assert event.last_error == "EMAIL_DELIVERY_FAILED"
        assert event.locked_at is None


@pytest.mark.usefixtures("clean_db")
def test_f4_worker_batch_reports_delivery_summary() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    _create_pending_event()
    sender = RecordingSender()

    summary = process_outbox_batch(
        session_factory=_session_factory,
        sender=sender,
        worker_id="worker-batch",
        now=now,
        frontend_host="http://frontend.localhost",
        batch_size=10,
        lease_seconds=300,
        max_attempts=3,
        backoff_base_seconds=30,
        backoff_max_seconds=600,
    )

    assert summary.claimed == 1
    assert summary.delivered == 1
    assert summary.retried == 0
    assert summary.dead_lettered == 0
    assert summary.claim_lost == 0
