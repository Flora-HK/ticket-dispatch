"""F4 独立 Worker 端到端验收。"""

import json
import os
import uuid
from collections.abc import Generator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.application import identity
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
from app.models.identity import User
from app.models.messaging import OutboxEvent
from app.models.teams import Team
from app.scripts import run_outbox_worker

MAILPIT_API = os.environ.get(
    "MAILPIT_URL",
    "http://127.0.0.1:8025",
).rstrip("/") + "/api/v1"


@pytest.fixture()
def f4_worker_db(clean_db: Session) -> Generator[None]:
    with Session(engine) as setup_session:
        seed_vs1_demo_data(setup_session)
    clean_db.expunge_all()
    yield
    clean_db.rollback()
    clean_db.expunge_all()


pytestmark = pytest.mark.usefixtures("f4_worker_db")


def _login(client: TestClient, email: str) -> dict[str, str]:
    response = client.post(
        f"{settings.API_V1_STR}/login/access-token",
        data={"username": email, "password": VS1_DEMO_PASSWORD},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _dispatch_one_ticket(client: TestClient) -> None:
    with Session(engine) as session:
        team = session.exec(select(Team).where(Team.name == VS1_TEAM_NAME)).one()
        handler = identity.get_user_by_email(
            session=session,
            email=VS1_HANDLER_EMAILS[0],
        )
        assert isinstance(handler, User)
    created = client.post(
        f"{settings.API_V1_STR}/tickets",
        headers={
            **_login(client, VS1_SUBMITTER_EMAIL),
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={
            "team_id": str(team.id),
            "title": "Worker 邮件工单",
            "description": "邮件不得包含这段工单正文。",
        },
    )
    assert created.status_code == 201, created.text
    dispatched = client.post(
        f"{settings.API_V1_STR}/tickets/{created.json()['id']}/dispatch",
        headers={
            **_login(client, VS1_DISPATCHER_EMAIL),
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={
            "mode": "MANUAL",
            "handler_id": str(handler.id),
            "reason": None,
            "expected_ticket_version": 1,
            "expected_assignment_id": None,
            "expected_assignment_version": None,
        },
    )
    assert dispatched.status_code == 201, dispatched.text


def test_f4_worker_once_delivers_dispatched_event_to_mailpit(
    client: TestClient,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    httpx.delete(f"{MAILPIT_API}/messages").raise_for_status()
    _dispatch_one_ticket(client)
    monkeypatch.setattr(settings, "SMTP_HOST", "127.0.0.1")
    monkeypatch.setattr(
        settings,
        "SMTP_PORT",
        int(os.environ.get("SMTP_PORT", "1025")),
    )
    monkeypatch.setattr(settings, "SMTP_TLS", False)
    monkeypatch.setattr(settings, "SMTP_SSL", False)
    monkeypatch.setattr(settings, "EMAILS_FROM_EMAIL", "tickets@example.com")
    monkeypatch.setattr(settings, "FRONTEND_HOST", "http://frontend.localhost")

    exit_code = run_outbox_worker.main(["--once"])

    assert exit_code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["claimed"] == 1
    assert summary["delivered"] == 1
    with Session(engine) as session:
        event = session.exec(select(OutboxEvent)).one()
        assert event.status == "DELIVERED"

    messages = httpx.get(f"{MAILPIT_API}/messages").raise_for_status().json()[
        "messages"
    ]
    assert len(messages) == 1
    assert messages[0]["Subject"] == "你收到一个新工单：Worker 邮件工单"
    assert messages[0]["To"][0]["Address"] == VS1_HANDLER_EMAILS[0]
