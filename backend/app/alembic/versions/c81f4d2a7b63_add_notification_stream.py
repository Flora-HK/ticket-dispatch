"""增加通知流持久顺序与接收人游标

Revision ID: c81f4d2a7b63
Revises: 8f6d2b7c4a90
Create Date: 2026-12-05 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "c81f4d2a7b63"
down_revision = "8f6d2b7c4a90"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE notification_stream_position_seq")
    op.add_column(
        "notification",
        sa.Column("stream_position", sa.BigInteger(), nullable=True),
    )
    op.execute(
        """
        WITH ordered AS (
            SELECT id, row_number() OVER (ORDER BY created_at, id) AS position
            FROM notification
        )
        UPDATE notification
        SET stream_position = ordered.position
        FROM ordered
        WHERE notification.id = ordered.id
        """
    )
    op.execute(
        "ALTER SEQUENCE notification_stream_position_seq "
        "OWNED BY notification.stream_position"
    )
    op.execute(
        "ALTER TABLE notification ALTER COLUMN stream_position "
        "SET DEFAULT nextval('notification_stream_position_seq'::regclass)"
    )
    op.execute(
        "SELECT setval("
        "'notification_stream_position_seq', "
        "COALESCE((SELECT MAX(stream_position) FROM notification), 0) + 1, "
        "false"
        ")"
    )
    op.alter_column(
        "notification",
        "stream_position",
        existing_type=sa.BigInteger(),
        nullable=False,
    )
    op.create_index(
        "ix_notification_recipient_stream_position",
        "notification",
        ["recipient_id", "stream_position"],
        unique=True,
    )
    op.create_table(
        "notification_stream_cursor",
        sa.Column("recipient_id", sa.UUID(), nullable=False),
        sa.Column(
            "last_position",
            sa.BigInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "last_position >= 0",
            name="ck_notification_stream_cursor_position",
        ),
        sa.ForeignKeyConstraint(
            ["recipient_id"],
            ["user.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("recipient_id"),
    )
    op.execute(
        """
        INSERT INTO notification_stream_cursor (recipient_id, last_position)
        SELECT recipient_id, MAX(stream_position)
        FROM notification
        GROUP BY recipient_id
        """
    )


def downgrade() -> None:
    op.drop_table("notification_stream_cursor")
    op.drop_index(
        "ix_notification_recipient_stream_position",
        table_name="notification",
    )
    op.drop_column("notification", "stream_position")
    op.execute("DROP SEQUENCE IF EXISTS notification_stream_position_seq")
