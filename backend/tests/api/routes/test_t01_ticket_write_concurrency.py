"""T01 Ticket 写链路锁顺序与锁后重读验收。"""

import hashlib
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, text
from sqlmodel import Session, select

from app.application import identity
from app.application.context import ActorContext
from app.application.tickets import commands as ticket_commands
from app.application.tickets.common import _load_visible_ticket
from app.core.config import settings
from app.core.db import engine
from app.core.seed import (
    VS1_DEMO_PASSWORD,
    VS1_SUBMITTER_EMAIL,
    VS1_TEAM_NAME,
    seed_vs1_demo_data,
)
from app.main import app
from app.models.activity import AuditLog
from app.models.idempotency import IdempotencyRecord
from app.models.teams import Team
from app.models.tickets import Ticket
from app.schemas.identity import UserCreate


@pytest.fixture()
def t01_db(clean_db: Session) -> Generator[None]:
    with Session(engine) as setup_session:
        seed_vs1_demo_data(setup_session)
    clean_db.expunge_all()
    yield
    clean_db.rollback()
    clean_db.expunge_all()


pytestmark = pytest.mark.usefixtures("t01_db")


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    response = client.post(
        f"{settings.API_V1_STR}/login/access-token",
        data={"username": email, "password": password},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _submitter_headers(client: TestClient) -> dict[str, str]:
    return _login(client, VS1_SUBMITTER_EMAIL, VS1_DEMO_PASSWORD)


def _idempotency_key() -> str:
    return str(uuid.uuid4())


def _team_id() -> uuid.UUID:
    with Session(engine) as session:
        team = session.exec(select(Team).where(Team.name == VS1_TEAM_NAME)).one()
        return team.id


def _create_ticket(client: TestClient, *, title: str = "T01 并发写测试") -> dict[str, object]:
    response = client.post(
        f"{settings.API_V1_STR}/tickets",
        headers={
            **_submitter_headers(client),
            "Idempotency-Key": _idempotency_key(),
        },
        json={
            "team_id": str(_team_id()),
            "title": title,
            "description": "用于验证 Ticket 写链路的锁顺序和锁后重读。",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _team_advisory_lock_id(team_id: uuid.UUID) -> int:
    digest = hashlib.sha256(f"team:{team_id}".encode()).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def test_t01_ticket_update_waits_for_team_advisory_lock(
    client: TestClient,
) -> None:
    ticket = _create_ticket(client)
    team_id = _team_id()
    payload = {
        "title": "等待 Team 锁后更新",
        "expected_version": 1,
    }

    with Session(engine) as lock_session:
        lock_session.exec(
            select(func.pg_advisory_xact_lock(_team_advisory_lock_id(team_id)))
        ).one()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                client.patch,
                f"{settings.API_V1_STR}/tickets/{ticket['id']}",
                headers={
                    **_submitter_headers(client),
                    "Idempotency-Key": _idempotency_key(),
                },
                json=payload,
            )
            try:
                with pytest.raises(FutureTimeout):
                    future.result(timeout=0.25)
            finally:
                lock_session.rollback()
            response = future.result(timeout=5)

    assert response.status_code == 200, response.text
    assert response.json()["title"] == payload["title"]
    assert response.json()["version"] == 2


def test_t01_ticket_comment_waits_for_team_advisory_lock(
    client: TestClient,
) -> None:
    ticket = _create_ticket(client)
    team_id = _team_id()

    with Session(engine) as lock_session:
        lock_session.exec(
            select(func.pg_advisory_xact_lock(_team_advisory_lock_id(team_id)))
        ).one()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                client.post,
                f"{settings.API_V1_STR}/tickets/{ticket['id']}/comments",
                headers={
                    **_submitter_headers(client),
                    "Idempotency-Key": _idempotency_key(),
                },
                json={"body": "等待 Team 锁后评论", "expected_ticket_version": 1},
            )
            try:
                with pytest.raises(FutureTimeout):
                    future.result(timeout=0.25)
            finally:
                lock_session.rollback()
            response = future.result(timeout=5)

    assert response.status_code == 201, response.text
    assert response.json()["body"] == "等待 Team 锁后评论"


def test_t01_hidden_ticket_write_does_not_wait_for_team_lock(
    client: TestClient,
) -> None:
    ticket = _create_ticket(client)
    with Session(engine) as session:
        hidden_user = identity.create_user(
            session=session,
            user_create=UserCreate(
                email="t01-hidden@example.com",
                password=VS1_DEMO_PASSWORD,
                full_name="T01 不可见用户",
            ),
        )
        identity.ensure_user_role(
            session=session,
            user_id=hidden_user.id,
            role_code="SUBMITTER",
        )
        session.commit()
    hidden_headers = _login(client, "t01-hidden@example.com", VS1_DEMO_PASSWORD)

    with Session(engine) as lock_session:
        lock_session.exec(
            select(func.pg_advisory_xact_lock(_team_advisory_lock_id(_team_id())))
        ).one()
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                client.post,
                f"{settings.API_V1_STR}/tickets/{ticket['id']}/comments",
                headers={
                    **hidden_headers,
                    "Idempotency-Key": _idempotency_key(),
                },
                json={"body": "不可见评论", "expected_ticket_version": 1},
            )
            try:
                response = future.result(timeout=1)
            finally:
                lock_session.rollback()

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "TICKET_NOT_FOUND"


def test_t01_visible_ticket_lock_refreshes_stale_identity(
    client: TestClient,
) -> None:
    ticket = _create_ticket(client, title="锁前旧标题")
    ticket_id = uuid.UUID(str(ticket["id"]))

    with Session(engine) as reader:
        submitter = identity.get_user_by_email(
            session=reader,
            email=VS1_SUBMITTER_EMAIL,
        )
        assert submitter is not None
        actor = ActorContext(
            user=submitter,
            roles=frozenset({"SUBMITTER"}),
            request_id=str(uuid.uuid4()),
        )
        stale_ticket, _team, _submitter = _load_visible_ticket(
            session=reader,
            actor=actor,
            ticket_id=ticket_id,
        )
        assert stale_ticket.version == 1
        assert stale_ticket.title == "锁前旧标题"

        with engine.begin() as writer:
            writer.execute(
                text(
                    "UPDATE ticket "
                    "SET title = :title, version = 2 "
                    "WHERE id = :ticket_id"
                ),
                {"title": "并发提交新标题", "ticket_id": ticket_id},
            )

        locked_ticket, _team, _submitter = _load_visible_ticket(
            session=reader,
            actor=actor,
            ticket_id=ticket_id,
            for_update=True,
        )

        assert locked_ticket.version == 2
        assert locked_ticket.title == "并发提交新标题"


def test_t01_different_keys_same_version_only_one_update_succeeds(
    client: TestClient,
) -> None:
    ticket = _create_ticket(client, title="并发更新前")
    headers = _submitter_headers(client)

    def update(title: str) -> object:
        return client.patch(
            f"{settings.API_V1_STR}/tickets/{ticket['id']}",
            headers={
                **headers,
                "Idempotency-Key": _idempotency_key(),
            },
            json={"title": title, "expected_version": 1},
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(update, ("并发标题甲", "并发标题乙")))

    statuses = sorted(response.status_code for response in responses)
    assert statuses == [200, 409], [response.text for response in responses]
    conflict = next(response for response in responses if response.status_code == 409)
    assert conflict.json()["error"]["code"] == "STALE_VERSION"

    with Session(engine) as session:
        ticket_row = session.get(Ticket, uuid.UUID(str(ticket["id"])))
        assert ticket_row is not None
        assert ticket_row.version == 2
        assert ticket_row.title in {"并发标题甲", "并发标题乙"}
        audits = session.exec(
            select(AuditLog).where(AuditLog.action == "TICKET_UPDATED")
        ).all()
        assert len(audits) == 1
        records = session.exec(
            select(IdempotencyRecord).where(
                IdempotencyRecord.command_scope == "UPDATE_TICKET"
            )
        ).all()
        assert len(records) == 1


def test_t01_ticket_update_failure_rolls_back_business_and_audit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = _create_ticket(client, title="事务回滚前")

    def fail_idempotency_result(**_kwargs: object) -> None:
        raise RuntimeError("injected idempotency snapshot failure")

    monkeypatch.setattr(
        ticket_commands,
        "finish_idempotent_command",
        fail_idempotency_result,
    )
    with TestClient(app, raise_server_exceptions=False) as failing_client:
        response = failing_client.patch(
            f"{settings.API_V1_STR}/tickets/{ticket['id']}",
            headers={
                **_submitter_headers(failing_client),
                "Idempotency-Key": _idempotency_key(),
            },
            json={"title": "不应提交的标题", "expected_version": 1},
        )
    assert response.status_code == 500

    with Session(engine) as session:
        ticket_row = session.get(Ticket, uuid.UUID(str(ticket["id"])))
        assert ticket_row is not None
        assert ticket_row.title == "事务回滚前"
        assert ticket_row.version == 1
        assert (
            session.exec(
                select(AuditLog).where(AuditLog.action == "TICKET_UPDATED")
            ).all()
            == []
        )
        assert (
            session.exec(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.command_scope == "UPDATE_TICKET"
                )
            ).all()
            == []
        )
