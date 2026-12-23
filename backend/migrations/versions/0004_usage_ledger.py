"""Usage ledger: requests and provider attempts.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _created_at() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _team_id() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "team_id", sa.Uuid, sa.ForeignKey("teams.id", ondelete="RESTRICT"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "usage_requests",
        sa.Column("id", sa.Uuid, primary_key=True),
        _team_id(),
        sa.Column(
            "api_key_id",
            sa.Uuid,
            sa.ForeignKey("api_keys.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("client_request_id", sa.String(128), nullable=False),
        sa.Column("stream", sa.Boolean, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="in_progress"),
        _created_at(),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('in_progress', 'succeeded', 'failed', 'interrupted')",
            name="ck_usage_requests_status",
        ),
    )
    op.create_index("ix_usage_requests_team_created", "usage_requests", ["team_id", "created_at"])
    op.create_table(
        "usage_attempts",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "request_id",
            sa.Uuid,
            sa.ForeignKey("usage_requests.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        _team_id(),
        sa.Column("attempt_number", sa.Integer, nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("reported_model", sa.String(200)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_kind", sa.String(32)),
        sa.Column("input_tokens", sa.BigInteger),
        sa.Column("output_tokens", sa.BigInteger),
        sa.Column("total_tokens", sa.BigInteger),
        sa.Column("input_inr_per_mtok", sa.Numeric(18, 8)),
        sa.Column("output_inr_per_mtok", sa.Numeric(18, 8)),
        sa.Column("cost_inr", sa.Numeric(20, 10)),
        sa.Column("cost_basis", sa.String(16), nullable=False),
        sa.Column("budget_month", sa.Date, nullable=False),
        _created_at(),
        sa.Column("dispatched_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("request_id", "attempt_number", name="uq_usage_attempts_number"),
        sa.CheckConstraint(
            "status IN ('reserved', 'dispatched', 'succeeded', 'failed', 'rejected', "
            "'interrupted', 'released')",
            name="ck_usage_attempts_status",
        ),
        sa.CheckConstraint("cost_inr >= 0", name="ck_usage_attempts_cost"),
        sa.CheckConstraint(
            "cost_basis IN ('unknown', 'not_billed', 'provider_usage', 'estimated')",
            name="ck_usage_attempts_cost_basis",
        ),
        # An unknown cost is empty, never zero; every other basis states an amount.
        sa.CheckConstraint(
            "(cost_basis = 'unknown') = (cost_inr IS NULL)",
            name="ck_usage_attempts_cost_known",
        ),
        sa.CheckConstraint(
            "cost_basis <> 'not_billed' OR cost_inr = 0", name="ck_usage_attempts_not_billed"
        ),
        # Empty counts pass these: usage may be unknown.
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0 AND total_tokens >= 0",
            name="ck_usage_attempts_tokens",
        ),
        sa.CheckConstraint(
            "input_inr_per_mtok BETWEEN 0 AND 1000000 "
            "AND output_inr_per_mtok BETWEEN 0 AND 1000000",
            name="ck_usage_attempts_price_range",
        ),
        sa.CheckConstraint(
            "(input_inr_per_mtok IS NULL) = (output_inr_per_mtok IS NULL)",
            name="ck_usage_attempts_price_pair",
        ),
        sa.CheckConstraint("attempt_number >= 1", name="ck_usage_attempts_attempt_number"),
        sa.CheckConstraint(
            "EXTRACT(DAY FROM budget_month) = 1", name="ck_usage_attempts_budget_month"
        ),
    )
    op.create_index("ix_usage_attempts_team_month", "usage_attempts", ["team_id", "budget_month"])


def downgrade() -> None:
    """Destroys the usage history."""
    op.drop_table("usage_attempts")
    op.drop_table("usage_requests")
