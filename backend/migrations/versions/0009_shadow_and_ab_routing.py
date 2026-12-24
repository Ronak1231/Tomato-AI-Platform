"""Add A/B routing experiments and shadow traffic tables.

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("ab_experiments"):
        op.create_table(
            "ab_experiments",
            sa.Column("id", sa.Uuid, primary_key=True),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column(
                "team_id",
                sa.Uuid,
                sa.ForeignKey("teams.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("variant_a_provider", sa.String(40), nullable=False),
            sa.Column("variant_a_model", sa.String(200), nullable=False),
            sa.Column("variant_b_provider", sa.String(40), nullable=False),
            sa.Column("variant_b_model", sa.String(200), nullable=False),
            sa.Column("traffic_b_pct", sa.Integer, nullable=False),
            sa.Column("winner_variant", sa.String(8), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint("traffic_b_pct >= 0 AND traffic_b_pct <= 100", name="ck_ab_pct"),
        )
        op.create_index("ix_ab_experiments_team_active", "ab_experiments", ["team_id", "is_active"])

    if not inspector.has_table("ab_observations"):
        op.create_table(
            "ab_observations",
            sa.Column("id", sa.Uuid, primary_key=True),
            sa.Column(
                "experiment_id",
                sa.Uuid,
                sa.ForeignKey("ab_experiments.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("team_id", sa.Uuid, nullable=False),
            sa.Column("request_id", sa.String(128), nullable=False),
            sa.Column("variant", sa.String(8), nullable=False),
            sa.Column("provider", sa.String(40), nullable=False),
            sa.Column("model", sa.String(200), nullable=False),
            sa.Column("succeeded", sa.Boolean, nullable=False),
            sa.Column("latency_ms", sa.Float, nullable=False),
            sa.Column("total_tokens", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("cost_inr", sa.Numeric(14, 8), nullable=False, server_default="0"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )
        op.create_index(
            "ix_ab_observations_exp_variant", "ab_observations", ["experiment_id", "variant"]
        )

    if not inspector.has_table("shadow_policies"):
        op.create_table(
            "shadow_policies",
            sa.Column("id", sa.Uuid, primary_key=True),
            sa.Column(
                "team_id",
                sa.Uuid,
                sa.ForeignKey("teams.id", ondelete="CASCADE"),
                nullable=True,
                unique=True,
            ),
            sa.Column("is_enabled", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("sample_rate_pct", sa.Integer, nullable=False, server_default="100"),
            sa.Column("candidate_provider", sa.String(40), nullable=False),
            sa.Column("candidate_model", sa.String(200), nullable=False),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.CheckConstraint(
                "sample_rate_pct >= 0 AND sample_rate_pct <= 100", name="ck_shadow_pct"
            ),
        )

    if not inspector.has_table("shadow_results"):
        op.create_table(
            "shadow_results",
            sa.Column("id", sa.Uuid, primary_key=True),
            sa.Column("team_id", sa.Uuid, nullable=False),
            sa.Column("request_id", sa.String(128), nullable=False),
            sa.Column("primary_provider", sa.String(40), nullable=False),
            sa.Column("primary_model", sa.String(200), nullable=False),
            sa.Column("primary_latency_ms", sa.Float, nullable=False),
            sa.Column("primary_cost_inr", sa.Numeric(14, 8), nullable=False, server_default="0"),
            sa.Column("primary_preview", sa.Text, nullable=False, server_default=""),
            sa.Column("candidate_provider", sa.String(40), nullable=False),
            sa.Column("candidate_model", sa.String(200), nullable=False),
            sa.Column("candidate_latency_ms", sa.Float, nullable=False),
            sa.Column("candidate_cost_inr", sa.Numeric(14, 8), nullable=False, server_default="0"),
            sa.Column("candidate_status", sa.String(32), nullable=False),
            sa.Column("candidate_preview", sa.Text, nullable=False, server_default=""),
            sa.Column("similarity_score", sa.Float, nullable=False, server_default="0"),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
        )
        op.create_index(
            "ix_shadow_results_team_created", "shadow_results", ["team_id", "created_at"]
        )


def downgrade() -> None:
    op.drop_table("shadow_results")
    op.drop_table("shadow_policies")
    op.drop_table("ab_observations")
    op.drop_table("ab_experiments")
