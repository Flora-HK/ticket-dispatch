"""add user auth version

Revision ID: 7b2f4c8d9a10
Revises: 2f3d4c5b6a71
Create Date: 2026-11-28 15:30:00.000000

F2 为 JWT 撤销建立独立认证版本；它与治理乐观锁 version 语义不同。
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "7b2f4c8d9a10"
down_revision = "2f3d4c5b6a71"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user",
        sa.Column(
            "auth_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    op.create_check_constraint(
        "ck_user_auth_version_positive",
        "user",
        "auth_version >= 1",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_user_auth_version_positive",
        "user",
        type_="check",
    )
    op.drop_column("user", "auth_version")
