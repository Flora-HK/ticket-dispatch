"""由外部调度器执行的过期幂等记录清理命令。"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence

from sqlmodel import Session

from app.application.idempotency_cleanup import cleanup_expired_idempotency
from app.core.db import engine
from app.models.common import get_datetime_utc

TASK_NAME = "cleanup_idempotency"
DEFAULT_BATCH_SIZE = 1000
DEFAULT_MAX_BATCHES = 100


def _positive_int(option_name: str) -> Callable[[str], int]:
    def parse(value: str) -> int:
        try:
            parsed = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"{option_name} must be an integer"
            ) from exc
        if parsed < 1:
            raise argparse.ArgumentTypeError(f"{option_name} must be positive")
        return parsed

    return parse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Delete expired idempotency records in bounded batches."
    )
    parser.add_argument(
        "--batch-size",
        type=_positive_int("--batch-size"),
        default=DEFAULT_BATCH_SIZE,
        help=f"Rows deleted per transaction (default: {DEFAULT_BATCH_SIZE}).",
    )
    parser.add_argument(
        "--max-batches",
        type=_positive_int("--max-batches"),
        default=DEFAULT_MAX_BATCHES,
        help=f"Maximum batches per run (default: {DEFAULT_MAX_BATCHES}).",
    )
    return parser


def _json_line(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cutoff = get_datetime_utc()
    try:
        result = cleanup_expired_idempotency(
            session_factory=lambda: Session(engine),
            cutoff=cutoff,
            batch_size=args.batch_size,
            max_batches=args.max_batches,
        )
    except Exception:
        sys.stderr.write(
            _json_line(
                {
                    "task": TASK_NAME,
                    "error": "CLEANUP_FAILED",
                }
            )
            + "\n"
        )
        return 1

    sys.stdout.write(
        _json_line(
            {
                "task": TASK_NAME,
                "cutoff": cutoff.isoformat().replace("+00:00", "Z"),
                "deleted": result.deleted_count,
                "batches": result.batches,
                "limit_reached": result.limit_reached,
            }
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
