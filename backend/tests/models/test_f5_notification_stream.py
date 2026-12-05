"""F5 通知流持久顺序与接收人游标。"""

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from sqlmodel import Session, select

from app.application.activity.notifications import (
    append_assignment_received_notification,
)
from app.application.identity import create_user
from app.models.activity import Notification, NotificationStreamCursor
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


def _assignment(
    session: Session,
    *,
    submitter: User,
    handler: User,
    suffix: str,
) -> tuple[Ticket, Assignment]:
    team = Team(name=f"F5 stream team {suffix}")
    session.add(team)
    session.flush()
    ticket = Ticket(
        team_id=team.id,
        submitter_id=submitter.id,
        title=f"F5 stream ticket {suffix}",
        description="F5 stream test",
    )
    session.add(ticket)
    session.flush()
    assignment = Assignment(
        ticket_id=ticket.id,
        handler_id=handler.id,
        assigned_by_id=submitter.id,
        dispatch_mode="MANUAL",
        strategy_code="MANUAL",
        strategy_version="v1",
    )
    session.add(assignment)
    session.flush()
    return ticket, assignment


def test_f5_notification_stream_positions_and_cursor_advance(
    clean_db: Session,
) -> None:
    submitter = _user(clean_db, "f5-submitter@example.com")
    first_handler = _user(clean_db, "f5-handler-one@example.com")
    second_handler = _user(clean_db, "f5-handler-two@example.com")
    started_at = datetime.now(UTC)

    clean_db.rollback()
    first_ticket, first_assignment = _assignment(
        clean_db,
        submitter=submitter,
        handler=first_handler,
        suffix="one",
    )
    first = append_assignment_received_notification(
        session=clean_db,
        recipient_id=first_handler.id,
        ticket_id=first_ticket.id,
        assignment_id=first_assignment.id,
        title="你收到一个新工单",
        message="第一条通知",
        created_at=started_at,
    )
    clean_db.commit()

    second_ticket, second_assignment = _assignment(
        clean_db,
        submitter=submitter,
        handler=first_handler,
        suffix="two",
    )
    other_ticket, other_assignment = _assignment(
        clean_db,
        submitter=submitter,
        handler=second_handler,
        suffix="other",
    )
    second = append_assignment_received_notification(
        session=clean_db,
        recipient_id=first_handler.id,
        ticket_id=second_ticket.id,
        assignment_id=second_assignment.id,
        title="你收到一个新工单",
        message="第二条通知",
        created_at=started_at + timedelta(seconds=1),
    )
    other = append_assignment_received_notification(
        session=clean_db,
        recipient_id=second_handler.id,
        ticket_id=other_ticket.id,
        assignment_id=other_assignment.id,
        title="你收到一个新工单",
        message="其他接收人的通知",
        created_at=started_at,
    )
    clean_db.commit()

    clean_db.refresh(first)
    clean_db.refresh(second)
    clean_db.refresh(other)
    first_cursor = clean_db.get(NotificationStreamCursor, first_handler.id)
    second_cursor = clean_db.get(NotificationStreamCursor, second_handler.id)

    assert first.stream_position == 1
    assert second.stream_position == 2
    assert other.stream_position == 3
    assert first_cursor is not None and first_cursor.last_position == 2
    assert second_cursor is not None and second_cursor.last_position == 3

    indexes = dict(
        clean_db.connection()
        .execute(
            sa.text(
                "select indexname, indexdef from pg_indexes "
                "where tablename = 'notification'"
            )
        )
        .all()
    )
    assert "ix_notification_recipient_stream_position" in indexes

    stored = clean_db.exec(
        select(Notification)
        .where(Notification.recipient_id == first_handler.id)
        .order_by(Notification.stream_position)
    ).all()
    assert [item.id for item in stored] == [first.id, second.id]
