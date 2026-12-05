"""增加邮件 Outbox 事件

Revision ID: 8f6d2b7c4a90
Revises: 7b2f4c8d9a10
Create Date: 2026-12-05 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "8f6d2b7c4a90"
down_revision = "7b2f4c8d9a10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "outbox_event",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("aggregate_type", sa.String(length=30), nullable=False),
        sa.Column("aggregate_id", sa.UUID(), nullable=False),
        sa.Column("dedup_key", sa.String(length=255), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(length=150), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "dead_lettered_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.CheckConstraint(
            "event_type IN ('ASSIGNMENT_RECEIVED')",
            name="ck_outbox_event_type",
        ),
        sa.CheckConstraint(
            "aggregate_type IN ('ASSIGNMENT')",
            name="ck_outbox_event_aggregate_type",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'DELIVERED', 'DEAD_LETTER')",
            name="ck_outbox_event_status",
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name="ck_outbox_event_attempts",
        ),
        sa.CheckConstraint(
            "(status = 'PENDING' AND delivered_at IS NULL "
            "AND dead_lettered_at IS NULL) OR "
            "(status = 'DELIVERED' AND delivered_at IS NOT NULL "
            "AND dead_lettered_at IS NULL AND locked_at IS NULL) OR "
            "(status = 'DEAD_LETTER' AND dead_lettered_at IS NOT NULL "
            "AND delivered_at IS NULL AND locked_at IS NULL "
            "AND last_error IS NOT NULL)",
            name="ck_outbox_event_terminal_fields",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedup_key", name="uq_outbox_event_dedup_key"),
    )
    op.create_index(
        "ix_outbox_event_pending_available",
        "outbox_event",
        ["status", "available_at", "id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_outbox_event_pending_available",
        table_name="outbox_event",
    )
    op.drop_table("outbox_event")
