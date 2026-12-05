"""F5 SSE 真实 HTTP 流、认证、重放和心跳。"""

import socket
import threading
import time
import uuid
from collections.abc import Generator, Iterator
from datetime import UTC, datetime

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.application.activity.notifications import (
    append_assignment_received_notification,
)
from app.application.identity import create_user, ensure_user_role
from app.core.config import settings
from app.core.db import engine
from app.main import app
from app.models.assignments import Assignment
from app.models.identity import User
from app.models.teams import Team, TeamMembership
from app.models.tickets import Ticket
from app.schemas.identity import UserCreate


@pytest.fixture(scope="module")
def live_server() -> Generator[str]:
    yield from _run_live_server()


@pytest.fixture(scope="module")
def second_live_server() -> Generator[str]:
    yield from _run_live_server()


@pytest.fixture()
def sse_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SSE_POLL_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(settings, "SSE_HEARTBEAT_SECONDS", 10)
    monkeypatch.setattr(settings, "SSE_BATCH_SIZE", 100)


def _run_live_server() -> Generator[str]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            response = httpx.get(
                f"{base_url}{settings.API_V1_STR}/health/live",
                timeout=0.5,
            )
            if response.status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    else:
        raise RuntimeError("live test server did not start")
    yield base_url
    server.should_exit = True
    thread.join(timeout=10)
    if thread.is_alive():
        server.force_exit = True
        thread.join(timeout=5)


def _user(session: Session, email: str) -> User:
    user = create_user(
        session=session,
        user_create=UserCreate(
            email=email,
            password="stream-api-password",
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
    team = Team(name=f"F5 API team {uuid.uuid4()}")
    session.add(team)
    session.flush()
    ticket = Ticket(
        team_id=team.id,
        submitter_id=submitter.id,
        title=title,
        description="F5 API test",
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
    notification = append_assignment_received_notification(
        session=session,
        recipient_id=recipient.id,
        ticket_id=ticket.id,
        assignment_id=assignment.id,
        title="你收到一个新工单",
        message=title,
        created_at=datetime.now(UTC),
    )
    session.commit()
    session.refresh(notification)
    return notification


def _auth_headers(client: TestClient, email: str) -> dict[str, str]:
    return _login_headers(client, email, "stream-api-password")


def _login_headers(
    client: TestClient,
    email: str,
    password: str,
) -> dict[str, str]:
    response = client.post(
        f"{settings.API_V1_STR}/login/access-token",
        data={"username": email, "password": password},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _sse_events(lines: Iterator[str]) -> Iterator[dict[str, str]]:
    fields: dict[str, str] = {}
    for line in lines:
        if not line:
            if fields:
                yield fields
                fields = {}
            continue
        if line.startswith(":"):
            fields["comment"] = line[1:].strip()
            continue
        name, _, value = line.partition(":")
        fields[name] = value.lstrip()


def _take_matching(
    events: Iterator[dict[str, str]],
    *,
    count: int,
    field: str,
    contains: str | None = None,
) -> list[dict[str, str]]:
    selected: list[dict[str, str]] = []
    for event in events:
        value = event.get(field, "")
        if contains is not None and contains not in value:
            continue
        if value:
            selected.append(event)
        if len(selected) == count:
            return selected
    raise AssertionError("SSE stream ended before expected events arrived")


def test_f5_stream_requires_bearer_auth(client: TestClient) -> None:
    response = client.get(f"{settings.API_V1_STR}/notifications/stream")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_REQUIRED"
    assert response.headers["WWW-Authenticate"] == "Bearer"

    query_token = client.get(
        f"{settings.API_V1_STR}/notifications/stream",
        params={"access_token": "not-a-bearer-header"},
    )
    assert query_token.status_code == 401
    assert query_token.json()["error"]["code"] == "AUTH_REQUIRED"


def test_f5_stream_rejects_other_users_last_event_id(
    client: TestClient,
    clean_db: Session,
) -> None:
    submitter = _user(clean_db, "f5-api-submitter@example.com")
    first = _user(clean_db, "f5-api-handler-one@example.com")
    second = _user(clean_db, "f5-api-handler-two@example.com")
    other = _notification(
        clean_db,
        submitter=submitter,
        recipient=second,
        title="其他用户通知",
    )
    response = client.get(
        f"{settings.API_V1_STR}/notifications/stream",
        headers={
            **_auth_headers(client, str(first.email)),
            "Last-Event-ID": str(other.id),
        },
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_LAST_EVENT_ID"


@pytest.mark.usefixtures("sse_settings")
def test_f5_live_stream_skips_history_without_last_event_id(
    client: TestClient,
    clean_db: Session,
    live_server: str,
) -> None:
    submitter = _user(clean_db, "f5-live-submitter@example.com")
    handler = _user(clean_db, "f5-live-handler@example.com")
    historical = _notification(
        clean_db,
        submitter=submitter,
        recipient=handler,
        title="连接前通知",
    )
    headers = _auth_headers(client, str(handler.email))
    with httpx.Client(
        base_url=live_server,
        timeout=httpx.Timeout(5, read=5),
    ) as http:
        with http.stream(
            "GET",
            f"{settings.API_V1_STR}/notifications/stream",
            headers=headers,
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith(
                "text/event-stream"
            )
            events = _sse_events(response.iter_lines())
            assert "connected" in next(events)["comment"]
            after_connect = _notification(
                clean_db,
                submitter=submitter,
                recipient=handler,
                title="连接后通知",
            )
            notification_event = _take_matching(
                events,
                count=1,
                field="event",
                contains="notification",
            )[0]

    assert notification_event["id"] == str(after_connect.id)
    assert notification_event["id"] != str(historical.id)
    assert "连接后通知" in notification_event["data"]


@pytest.mark.usefixtures("sse_settings")
def test_f5_live_stream_replays_after_last_event_id_in_order(
    client: TestClient,
    clean_db: Session,
    live_server: str,
) -> None:
    submitter = _user(clean_db, "f5-replay-submitter@example.com")
    handler = _user(clean_db, "f5-replay-handler@example.com")
    first = _notification(
        clean_db,
        submitter=submitter,
        recipient=handler,
        title="已收到通知",
    )
    second = _notification(
        clean_db,
        submitter=submitter,
        recipient=handler,
        title="遗漏通知一",
    )
    third = _notification(
        clean_db,
        submitter=submitter,
        recipient=handler,
        title="遗漏通知二",
    )
    headers = {
        **_auth_headers(client, str(handler.email)),
        "Last-Event-ID": str(first.id),
    }

    with httpx.Client(
        base_url=live_server,
        timeout=httpx.Timeout(5, read=5),
    ) as http:
        with http.stream(
            "GET",
            f"{settings.API_V1_STR}/notifications/stream",
            headers=headers,
        ) as response:
            assert response.status_code == 200
            events = _sse_events(response.iter_lines())
            received = [
                event["id"]
                for event in _take_matching(
                    events,
                    count=2,
                    field="event",
                    contains="notification",
                )
            ]

    assert received == [str(second.id), str(third.id)]


@pytest.mark.usefixtures("sse_settings")
def test_f5_live_stream_emits_configurable_heartbeat(
    client: TestClient,
    clean_db: Session,
    live_server: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler = _user(clean_db, "f5-heartbeat-handler@example.com")
    monkeypatch.setattr(settings, "SSE_HEARTBEAT_SECONDS", 0.1)
    headers = _auth_headers(client, str(handler.email))

    with httpx.Client(
        base_url=live_server,
        timeout=httpx.Timeout(5, read=5),
    ) as http:
        with http.stream(
            "GET",
            f"{settings.API_V1_STR}/notifications/stream",
            headers=headers,
        ) as response:
            events = _sse_events(response.iter_lines())
            heartbeat = _take_matching(
                events,
                count=1,
                field="comment",
                contains="heartbeat",
            )[0]["comment"]

    assert heartbeat


@pytest.mark.usefixtures("sse_settings")
def test_f5_client_cancel_releases_stream_sessions(
    client: TestClient,
    clean_db: Session,
    live_server: str,
) -> None:
    handler = _user(clean_db, "f5-cancel-handler@example.com")
    headers = _auth_headers(client, str(handler.email))
    baseline = engine.pool.checkedout()

    with httpx.Client(
        base_url=live_server,
        timeout=httpx.Timeout(5, read=5),
    ) as http:
        with http.stream(
            "GET",
            f"{settings.API_V1_STR}/notifications/stream",
            headers=headers,
        ) as response:
            events = _sse_events(response.iter_lines())
            assert "connected" in next(events)["comment"]

    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and engine.pool.checkedout() > baseline:
        time.sleep(0.05)
    assert engine.pool.checkedout() <= baseline


@pytest.mark.usefixtures("sse_settings")
def test_f5_notification_created_on_one_instance_reaches_stream_on_another(
    client: TestClient,
    clean_db: Session,
    live_server: str,
    second_live_server: str,
) -> None:
    submitter = _user(clean_db, "f5-multi-submitter@example.com")
    handler = _user(clean_db, "f5-multi-handler@example.com")
    ensure_user_role(
        session=clean_db,
        user_id=handler.id,
        role_code="HANDLER",
    )
    team = Team(name=f"F5 multi-instance {uuid.uuid4()}")
    clean_db.add(team)
    clean_db.flush()
    clean_db.add(
        TeamMembership(
            team_id=team.id,
            user_id=handler.id,
            is_available=True,
        )
    )
    ticket = Ticket(
        team_id=team.id,
        submitter_id=submitter.id,
        title="跨实例实时通知",
        description="由实例 A 派发，由实例 B 推送。",
    )
    clean_db.add(ticket)
    clean_db.commit()
    clean_db.refresh(ticket)

    handler_headers = _auth_headers(client, str(handler.email))
    admin_headers = {
        **_login_headers(
            client,
            str(settings.FIRST_SUPERUSER),
            settings.FIRST_SUPERUSER_PASSWORD,
        ),
        "Idempotency-Key": str(uuid.uuid4()),
    }

    with httpx.Client(
        base_url=second_live_server,
        timeout=httpx.Timeout(10, read=10),
    ) as stream_http:
        with stream_http.stream(
            "GET",
            f"{settings.API_V1_STR}/notifications/stream",
            headers=handler_headers,
        ) as response:
            events = _sse_events(response.iter_lines())
            assert "connected" in next(events)["comment"]
            dispatched = httpx.post(
                f"{live_server}{settings.API_V1_STR}"
                f"/tickets/{ticket.id}/dispatch",
                headers=admin_headers,
                json={
                    "mode": "MANUAL",
                    "handler_id": str(handler.id),
                    "reason": None,
                    "expected_ticket_version": 1,
                    "expected_assignment_id": None,
                    "expected_assignment_version": None,
                },
                timeout=10,
            )
            assert dispatched.status_code == 201, dispatched.text
            event = _take_matching(
                events,
                count=1,
                field="event",
                contains="notification",
            )[0]

    assert "跨实例实时通知" in event["data"]
