"""查看和人工重放死信 Outbox 事件。"""

import argparse
import json
import sys
import uuid
from collections.abc import Sequence

from sqlmodel import Session

from app.application.messaging.outbox import (
    list_outbox_dead_letters,
    replay_outbox_dead_letter,
)
from app.core.db import engine
from app.models.common import get_datetime_utc

TASK_NAME = "outbox_admin"


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("--limit must be positive")
    return parsed


def _json_line(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Inspect or replay dead letters.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    list_parser = subparsers.add_parser("list-dead")
    list_parser.add_argument(
        "--limit",
        type=_positive_int,
        default=50,
    )
    replay_parser = subparsers.add_parser("replay")
    replay_parser.add_argument("event_id", type=uuid.UUID)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    def session_factory() -> Session:
        return Session(engine)

    if args.command == "list-dead":
        events = list_outbox_dead_letters(
            session_factory=session_factory,
            limit=args.limit,
        )
        sys.stdout.write(
            _json_line(
                {
                    "task": TASK_NAME,
                    "count": len(events),
                    "items": [
                        {
                            "id": str(event.id),
                            "event_type": event.event_type,
                            "aggregate_id": str(event.aggregate_id),
                            "attempts": event.attempts,
                            "last_error": event.last_error,
                            "dead_lettered_at": (
                                event.dead_lettered_at.isoformat().replace(
                                    "+00:00", "Z"
                                )
                            ),
                        }
                        for event in events
                    ],
                }
            )
            + "\n"
        )
        return 0

    replayed = replay_outbox_dead_letter(
        session_factory=session_factory,
        event_id=args.event_id,
        now=get_datetime_utc(),
    )
    if not replayed:
        sys.stderr.write(
            _json_line(
                {
                    "task": TASK_NAME,
                    "action": "replay",
                    "error": "EVENT_NOT_DEAD",
                }
            )
            + "\n"
        )
        return 1
    sys.stdout.write(
        _json_line(
            {
                "task": TASK_NAME,
                "action": "replay",
                "event_id": str(args.event_id),
                "replayed": True,
            }
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
