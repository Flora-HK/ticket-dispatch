"""独立邮件 Outbox Worker 进程。"""

import argparse
import json
import os
import signal
import sys
import threading
import uuid
from collections.abc import Sequence

from sqlmodel import Session

from app.application.messaging.email_worker import (
    OutboxBatchResult,
    process_outbox_batch,
)
from app.core.config import settings
from app.core.db import engine
from app.infrastructure.email.sender import SmtpAssignmentEmailSender
from app.models.common import get_datetime_utc


def _summary_payload(
    *,
    worker_id: str,
    summary: OutboxBatchResult,
) -> dict[str, object]:
    return {
        "task": "outbox_worker",
        "worker_id": worker_id,
        "claimed": summary.claimed,
        "delivered": summary.delivered,
        "retried": summary.retried,
        "dead_lettered": summary.dead_lettered,
        "claim_lost": summary.claim_lost,
    }


def _write_summary(payload: dict[str, object]) -> None:
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    sys.stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Process email Outbox events.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process at most one batch, then exit.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        sender = SmtpAssignmentEmailSender.from_settings(
            settings_values=settings.model_dump()
        )
    except ValueError:
        sys.stderr.write(
            '{"task":"outbox_worker","error":"SMTP_CONFIGURATION_INVALID"}\n'
        )
        return 1

    worker_id = os.environ.get("HOSTNAME", f"outbox-worker-{uuid.uuid4()}")
    stop_event = threading.Event()

    def request_stop(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    while not stop_event.is_set():
        summary = process_outbox_batch(
            session_factory=lambda: Session(engine),
            sender=sender,
            worker_id=worker_id,
            now=get_datetime_utc(),
            frontend_host=settings.FRONTEND_HOST,
            batch_size=settings.OUTBOX_WORKER_BATCH_SIZE,
            lease_seconds=settings.OUTBOX_LEASE_SECONDS,
            max_attempts=settings.OUTBOX_MAX_ATTEMPTS,
            backoff_base_seconds=settings.OUTBOX_BACKOFF_BASE_SECONDS,
            backoff_max_seconds=settings.OUTBOX_BACKOFF_MAX_SECONDS,
        )
        if summary.claimed or args.once:
            _write_summary(
                _summary_payload(worker_id=worker_id, summary=summary)
            )
        if args.once:
            return 0
        stop_event.wait(settings.OUTBOX_POLL_INTERVAL_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
