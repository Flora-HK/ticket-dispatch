"""F4 派发事务内邮件 Outbox 验收。"""

import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.application import identity
from app.application.dispatch import commands as dispatch_commands
from app.core.config import settings
from app.core.db import engine
from app.core.seed import (
    VS1_DEMO_PASSWORD,
    VS1_DISPATCHER_EMAIL,
    VS1_HANDLER_EMAILS,
    VS1_SUBMITTER_EMAIL,
    VS1_TEAM_NAME,
    seed_vs1_demo_data,
)
from app.main import app
from app.models.activity import AuditLog, Notification
from app.models.assignments import Assignment
from app.models.idempotency import IdempotencyRecord
from app.models.identity import User
from app.models.messaging import OutboxEvent
from app.models.teams import Team
from app.models.tickets import Ticket


@pytest.fixture()
def f4_db(clean_db: Session) -> Generator[None]:
    with Session(engine) as setup_session:
        seed_vs1_demo_data(setup_session)
    clean_db.expunge_all()
    yield
    clean_db.rollback()
    clean_db.expunge_all()


pytestmark = pytest.mark.usefixtures("f4_db")


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    response = client.post(
        f"{settings.API_V1_STR}/login/access-token",
        data={"username": email, "password": password},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _user(session: Session, email: str) -> User:
    user = identity.get_user_by_email(session=session, email=email)
    assert user is not None
    return user


def _team_id() -> uuid.UUID:
    with Session(engine) as session:
        team = session.exec(select(Team).where(Team.name == VS1_TEAM_NAME)).one()
        return team.id


def _create_ticket(client: TestClient) -> dict[str, object]:
    response = client.post(
        f"{settings.API_V1_STR}/tickets",
        headers={
            **_login(client, VS1_SUBMITTER_EMAIL, VS1_DEMO_PASSWORD),
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={
            "team_id": str(_team_id()),
            "title": "需要邮件通知的工单",
            "description": "邮件中不得出现这段正文。",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _dispatch_payload(handler_id: uuid.UUID) -> dict[str, object]:
    return {
        "mode": "MANUAL",
        "handler_id": str(handler_id),
        "reason": None,
        "expected_ticket_version": 1,
        "expected_assignment_id": None,
        "expected_assignment_version": None,
    }


def test_f4_dispatch_enqueues_one_email_event_and_replay_does_not_duplicate(
    client: TestClient,
) -> None:
    ticket = _create_ticket(client)
    with Session(engine) as session:
        handler_id = _user(session, VS1_HANDLER_EMAILS[0]).id
    headers = {
        **_login(client, VS1_DISPATCHER_EMAIL, VS1_DEMO_PASSWORD),
        "Idempotency-Key": str(uuid.uuid4()),
    }
    payload = _dispatch_payload(handler_id)
    url = f"{settings.API_V1_STR}/tickets/{ticket['id']}/dispatch"

    first = client.post(url, headers=headers, json=payload)
    assert first.status_code == 201, first.text
    replay = client.post(url, headers=headers, json=payload)
    assert replay.status_code == 201
    assert replay.json() == first.json()

    with Session(engine) as session:
        assignment = session.exec(select(Assignment)).one()
        notification = session.exec(select(Notification)).one()
        outbox = session.exec(select(OutboxEvent)).one()
        assert outbox.event_type == "ASSIGNMENT_RECEIVED"
        assert outbox.aggregate_type == "ASSIGNMENT"
        assert outbox.aggregate_id == assignment.id
        assert outbox.dedup_key == (
            f"email:assignment:{assignment.id}:ASSIGNMENT_RECEIVED"
        )
        assert outbox.payload == {
            "notification_id": str(notification.id),
            "recipient_id": str(handler_id),
            "ticket_id": str(ticket["id"]),
        }
        assert outbox.status == "PENDING"
        assert outbox.attempts == 0


def test_f4_outbox_failure_rolls_back_dispatch_transaction(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = _create_ticket(client)
    with Session(engine) as session:
        handler_id = _user(session, VS1_HANDLER_EMAILS[0]).id

    class BrokenOutbox:
        def __init__(self, **_kwargs: object) -> None:
            raise RuntimeError("injected outbox failure")

    monkeypatch.setattr(dispatch_commands, "OutboxEvent", BrokenOutbox)
    with TestClient(app, raise_server_exceptions=False) as failing_client:
        response = failing_client.post(
            f"{settings.API_V1_STR}/tickets/{ticket['id']}/dispatch",
            headers={
                **_login(
                    failing_client,
                    VS1_DISPATCHER_EMAIL,
                    VS1_DEMO_PASSWORD,
                ),
                "Idempotency-Key": str(uuid.uuid4()),
            },
            json=_dispatch_payload(handler_id),
        )
    assert response.status_code == 500

    with Session(engine) as session:
        ticket_row = session.get(Ticket, uuid.UUID(str(ticket["id"])))
        assert ticket_row is not None
        assert ticket_row.status == "PENDING_ASSIGNMENT"
        assert ticket_row.version == 1
        assert session.exec(select(Assignment)).all() == []
        assert session.exec(select(Notification)).all() == []
        assert session.exec(select(OutboxEvent)).all() == []
        assert (
            session.exec(
                select(AuditLog).where(
                    AuditLog.action == "ASSIGNMENT_CREATED"
                )
            ).all()
            == []
        )
        assert (
            session.exec(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.command_scope == "DISPATCH_TICKET"
                )
            ).all()
            == []
        )
