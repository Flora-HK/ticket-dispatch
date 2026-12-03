"""跨用例共享的 PostgreSQL 事务锁。"""

import hashlib
import uuid

from sqlalchemy import text
from sqlmodel import Session


def team_advisory_lock_id(team_id: uuid.UUID) -> int:
    """把 Team UUID 映射为 PostgreSQL 有符号 BIGINT 事务锁键。"""

    digest = hashlib.sha256(f"team:{team_id}".encode()).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


def acquire_team_advisory_lock(*, session: Session, team_id: uuid.UUID) -> None:
    """在当前事务中获取 Team 级派发 Advisory Lock。"""

    session.connection().execute(
        text("SELECT pg_advisory_xact_lock(:lock_id)"),
        {"lock_id": team_advisory_lock_id(team_id)},
    )
