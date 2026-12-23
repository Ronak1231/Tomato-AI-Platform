"""Budgets, token limits, and guardrail configuration on teams.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("teams", sa.Column("token_budget", sa.BigInteger))
    op.create_check_constraint(
        "ck_teams_token_budget", "teams", "token_budget IS NULL OR token_budget >= 0"
    )
    op.add_column(
        "teams",
        sa.Column(
            "guardrail_config",
            JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.create_table(
        "budget_reservations",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "request_id",
            sa.Uuid,
            sa.ForeignKey("usage_requests.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "team_id",
            sa.Uuid,
            sa.ForeignKey("teams.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("budget_month", sa.Date, nullable=False),
        sa.Column("reserved_inr", sa.Numeric(20, 10), nullable=False),
        sa.Column("reserved_tokens", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('active', 'settled', 'released', 'expired')",
            name="ck_budget_reservations_status",
        ),
        sa.CheckConstraint("reserved_inr >= 0", name="ck_budget_reservations_inr"),
        sa.CheckConstraint("reserved_tokens >= 0", name="ck_budget_reservations_tokens"),
        sa.CheckConstraint(
            "EXTRACT(DAY FROM budget_month) = 1",
            name="ck_budget_reservations_budget_month",
        ),
    )
    op.create_index(
        "ix_budget_reservations_team_month_status",
        "budget_reservations",
        ["team_id", "budget_month", "status"],
    )

    op.create_table(
        "budget_events",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "team_id",
            sa.Uuid,
            sa.ForeignKey("teams.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("budget_month", sa.Date, nullable=False),
        sa.Column("amount_inr", sa.Numeric(20, 10), nullable=False, server_default="0"),
        sa.Column("tokens", sa.BigInteger, nullable=False, server_default="0"),
        sa.Column("detail", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "event_type IN ('reserved', 'settled', 'released', 'expired', 'exceeded', 'warning')",
            name="ck_budget_events_type",
        ),
    )
    op.create_index("ix_budget_events_team_created", "budget_events", ["team_id", "created_at"])


def downgrade() -> None:
    op.drop_table("budget_events")
    op.drop_table("budget_reservations")
    op.drop_column("teams", "guardrail_config")
    op.drop_constraint("ck_teams_token_budget", "teams", type_="check")
    op.drop_column("teams", "token_budget")
