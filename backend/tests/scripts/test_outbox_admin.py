"""F4 Outbox 死信查询与人工重放命令验收。"""

import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlmodel import Session

from app.core.db import engine
from app.models.messaging import OutboxEvent
from app.scripts import outbox_admin


def _dead_event() -> uuid.UUID:
    with Session(engine) as session:
        event = OutboxEvent(
            event_type="ASSIGNMENT_RECEIVED",
            aggregate_type="ASSIGNMENT",
            aggregate_id=uuid.uuid4(),
            dedup_key=f"dead-{uuid.uuid4()}",
            payload={"notification_id": str(uuid.uuid4())},
            status="DEAD_LETTER",
            attempts=5,
            last_error="SMTP_FAILED",
            dead_lettered_at=datetime(2026, 12, 5, 12, 0, tzinfo=UTC),
        )
        session.add(event)
        session.commit()
        return event.id


@pytest.mark.usefixtures("clean_db")
def test_f4_admin_lists_dead_letters_without_payload(
    capsys: pytest.CaptureFixture[str],
) -> None:
    event_id = _dead_event()

    exit_code = outbox_admin.main(["list-dead", "--limit", "10"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["task"] == "outbox_admin"
    assert payload["count"] == 1
    assert payload["items"][0]["id"] == str(event_id)
    assert payload["items"][0]["attempts"] == 5
    assert payload["items"][0]["last_error"] == "SMTP_FAILED"
    assert "payload" not in payload["items"][0]


@pytest.mark.usefixtures("clean_db")
def test_f4_admin_replays_only_dead_letter(
    capsys: pytest.CaptureFixture[str],
) -> None:
    event_id = _dead_event()

    exit_code = outbox_admin.main(["replay", str(event_id)])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "task": "outbox_admin",
        "action": "replay",
        "event_id": str(event_id),
        "replayed": True,
    }
    with Session(engine) as session:
        event = session.get(OutboxEvent, event_id)
        assert event is not None
        assert event.status == "PENDING"


@pytest.mark.usefixtures("clean_db")
def test_f4_admin_replay_missing_or_non_dead_exits_nonzero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = outbox_admin.main(["replay", str(uuid.uuid4())])

    assert exit_code == 1
    assert json.loads(capsys.readouterr().err)["error"] == "EVENT_NOT_DEAD"
