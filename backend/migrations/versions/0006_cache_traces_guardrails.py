"""Semantic cache, guardrail events, and trace observability columns.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import UserDefinedType

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


class _Vector(UserDefinedType):  # type: ignore[type-arg]
    def __init__(self, dim: int = 128) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: object) -> str:
        return f"vector({self.dim})"


def upgrade() -> None:
    op.add_column("usage_requests", sa.Column("requested_model", sa.String(200)))
    op.add_column("usage_requests", sa.Column("provider", sa.String(40)))
    op.add_column("usage_requests", sa.Column("model", sa.String(200)))
    op.add_column("usage_requests", sa.Column("latency_ms", sa.Float))
    op.add_column("usage_requests", sa.Column("ttft_ms", sa.Float))
    op.add_column(
        "usage_requests",
        sa.Column("cache_hit", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.add_column("usage_requests", sa.Column("cache_type", sa.String(16)))
    op.add_column(
        "usage_requests",
        sa.Column("fallback_used", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.add_column("usage_requests", sa.Column("guardrail_action", sa.String(32)))
    op.add_column("usage_requests", sa.Column("error_code", sa.String(64)))
    op.add_column("usage_requests", sa.Column("prompt_id", sa.Uuid))
    op.add_column("usage_requests", sa.Column("prompt_version", sa.Integer))
    op.add_column("usage_requests", sa.Column("input_tokens", sa.BigInteger))
    op.add_column("usage_requests", sa.Column("output_tokens", sa.BigInteger))
    op.add_column("usage_requests", sa.Column("total_tokens", sa.BigInteger))
    op.add_column("usage_requests", sa.Column("cost_inr", sa.Numeric(20, 10)))

    op.create_table(
        "semantic_cache",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "team_id",
            sa.Uuid,
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("cache_key", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("prompt_text", sa.Text, nullable=False),
        sa.Column("embedding", _Vector(128)),
        sa.Column("response_json", JSONB, nullable=False),
        sa.Column("ttl_seconds", sa.Integer, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hit_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("team_id", "cache_key", name="uq_semantic_cache_team_key"),
    )
    op.create_index(
        "ix_semantic_cache_team_model_expires",
        "semantic_cache",
        ["team_id", "model", "expires_at"],
    )

    op.create_table(
        "guardrail_events",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "team_id",
            sa.Uuid,
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("request_id", sa.String(128)),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("summary", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_guardrail_events_team_created", "guardrail_events", ["team_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("guardrail_events")
    op.drop_table("semantic_cache")
    for col in (
        "cost_inr",
        "total_tokens",
        "output_tokens",
        "input_tokens",
        "prompt_version",
        "prompt_id",
        "error_code",
        "guardrail_action",
        "fallback_used",
        "cache_type",
        "cache_hit",
        "ttft_ms",
        "latency_ms",
        "model",
        "provider",
        "requested_model",
    ):
        op.drop_column("usage_requests", col)
