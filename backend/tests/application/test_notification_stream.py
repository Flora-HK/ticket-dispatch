"""F5 通知流读取、重放和接收人隔离。"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlmodel import Session

from app.application.activity.notifications import (
    append_assignment_received_notification,
    read_notification_stream_batch,
    resolve_notification_stream_position,
)
from app.application.context import ActorContext
from app.application.identity import create_user
from app.core.errors import APIError
from app.models.assignments import Assignment
from app.models.identity import User
from app.models.teams import Team
from app.models.tickets import Ticket
from app.schemas.identity import UserCreate


def _user(session: Session, email: str) -> User:
    user = create_user(
        session=session,
        user_create=UserCreate(
            email=email,
            password="stream-test-password",
        ),
    )
    session.commit()
    session.refresh(user)
    return user


def _notification(
    session: Session,
    *,
    submitter: User,
    recipient: User,
    title: str,
):
    team = Team(name=f"F5 query team {uuid.uuid4()}")
    session.add(team)
    session.flush()
    ticket = Ticket(
        team_id=team.id,
        submitter_id=submitter.id,
        title=title,
        description="F5 query test",
    )
    session.add(ticket)
    session.flush()
    assignment = Assignment(
        ticket_id=ticket.id,
        handler_id=recipient.id,
        assigned_by_id=submitter.id,
        dispatch_mode="MANUAL",
        strategy_code="MANUAL",
        strategy_version="v1",
    )
    session.add(assignment)
    session.flush()
    return append_assignment_received_notification(
        session=session,
        recipient_id=recipient.id,
        ticket_id=ticket.id,
        assignment_id=assignment.id,
        title="你收到一个新工单",
        message=title,
        created_at=datetime.now(UTC),
    )


def _actor(user: User) -> ActorContext:
    return ActorContext(
        user=user,
        roles=frozenset({"HANDLER"}),
        request_id=str(uuid.uuid4()),
    )


def test_f5_stream_snapshot_skips_existing_and_last_id_replays_after_it(
    clean_db: Session,
) -> None:
    submitter = _user(clean_db, "f5-read-submitter@example.com")
    handler = _user(clean_db, "f5-read-handler@example.com")
    first = _notification(
        clean_db,
        submitter=submitter,
        recipient=handler,
        title="第一条",
    )
    second = _notification(
        clean_db,
        submitter=submitter,
        recipient=handler,
        title="第二条",
    )
    clean_db.commit()
    actor = _actor(handler)

    empty_snapshot = read_notification_stream_batch(
        session=clean_db,
        actor=actor,
        after_position=resolve_notification_stream_position(
            session=clean_db,
            actor=actor,
            last_event_id=None,
        ),
        limit=100,
    )
    assert empty_snapshot == []

    replay = read_notification_stream_batch(
        session=clean_db,
        actor=actor,
        after_position=resolve_notification_stream_position(
            session=clean_db,
            actor=actor,
            last_event_id=str(first.id),
        ),
        limit=100,
    )
    assert [item.notification.id for item in replay] == [second.id]
    assert replay[0].notification.title == "你收到一个新工单"
    assert replay[0].notification.message == "第二条"


def test_f5_stream_last_id_is_recipient_scoped(
    clean_db: Session,
) -> None:
    submitter = _user(clean_db, "f5-scope-submitter@example.com")
    first_handler = _user(clean_db, "f5-scope-handler-one@example.com")
    second_handler = _user(clean_db, "f5-scope-handler-two@example.com")
    first = _notification(
        clean_db,
        submitter=submitter,
        recipient=first_handler,
        title="本人通知",
    )
    other = _notification(
        clean_db,
        submitter=submitter,
        recipient=second_handler,
        title="他人通知",
    )
    clean_db.commit()

    with pytest.raises(APIError) as hidden:
        resolve_notification_stream_position(
            session=clean_db,
            actor=_actor(first_handler),
            last_event_id=str(other.id),
        )
    assert hidden.value.status_code == 422
    assert hidden.value.code == "INVALID_LAST_EVENT_ID"

    batch = read_notification_stream_batch(
        session=clean_db,
        actor=_actor(first_handler),
        after_position=(first.stream_position or 0) - 1,
        limit=100,
    )
    assert [item.notification.id for item in batch] == [first.id]
