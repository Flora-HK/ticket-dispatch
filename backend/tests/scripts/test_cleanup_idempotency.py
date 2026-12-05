"""F3 幂等清理命令入口验收。"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlmodel import Session, select

from app.application import identity
from app.core.db import engine
from app.models.common import IDEMPOTENCY_RETENTION
from app.models.idempotency import IdempotencyRecord
from app.models.identity import User
from app.schemas.identity import UserCreate
from app.scripts import cleanup_idempotency as cleanup_script


def _create_expired_record(clean_db: Session) -> str:
    actor: User = identity.create_user(
        session=clean_db,
        user_create=UserCreate(
            email="f3-cli@example.com",
            password="f3-test-password",
        ),
    )
    expires_at = datetime.now(UTC) - timedelta(days=1)
    clean_db.add(
        IdempotencyRecord(
            actor_user_id=actor.id,
            command_scope="F3_CLI_TEST",
            idempotency_key="cli-expired",
            request_hash="b" * 64,
            response_status=201,
            response_body={},
            created_at=expires_at - IDEMPOTENCY_RETENTION,
            expires_at=expires_at,
        )
    )
    clean_db.commit()
    return "cli-expired"


def test_f3_cli_emits_machine_readable_success(
    clean_db: Session,
    capsys: pytest.CaptureFixture[str],
) -> None:
    key = _create_expired_record(clean_db)

    exit_code = cleanup_script.main(
        ["--batch-size", "10", "--max-batches", "2"]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["task"] == "cleanup_idempotency"
    assert payload["deleted"] == 1
    assert payload["batches"] == 1
    assert payload["limit_reached"] is False
    assert payload["cutoff"].endswith("Z")
    with Session(engine) as session:
        assert (
            session.exec(
                select(IdempotencyRecord).where(
                    IdempotencyRecord.idempotency_key == key
                )
            ).all()
            == []
        )


def test_f3_cli_rejects_non_positive_batch_size(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cleanup_script.main(["--batch-size", "0"])

    assert exc_info.value.code == 2
    assert "--batch-size must be positive" in capsys.readouterr().err


def test_f3_cli_failure_exits_nonzero_without_leaking_error_details(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_cleanup(**_kwargs: object) -> object:
        raise RuntimeError("postgresql://user:secret@database/app")

    monkeypatch.setattr(
        cleanup_script,
        "cleanup_expired_idempotency",
        fail_cleanup,
    )

    exit_code = cleanup_script.main(
        ["--batch-size", "10", "--max-batches", "2"]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "secret" not in captured.err
    assert json.loads(captured.err) == {
        "task": "cleanup_idempotency",
        "error": "CLEANUP_FAILED",
    }
