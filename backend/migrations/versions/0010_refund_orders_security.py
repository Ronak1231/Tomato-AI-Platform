"""Add team_id ownership and cumulative refunded_amount_inr to refund_orders."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {col["name"] for col in inspector.get_columns("refund_orders")}
    if "team_id" not in cols:
        op.add_column(
            "refund_orders",
            sa.Column(
                "team_id",
                sa.Uuid,
                sa.ForeignKey("teams.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
    if "refunded_amount_inr" not in cols:
        op.add_column(
            "refund_orders",
            sa.Column(
                "refunded_amount_inr",
                sa.Numeric(12, 2),
                nullable=False,
                server_default="0",
            ),
        )
    indexes = {idx["name"] for idx in inspector.get_indexes("refund_orders")}
    if "ix_refund_orders_team_id" not in indexes:
        op.create_index("ix_refund_orders_team_id", "refund_orders", ["team_id"])


def downgrade() -> None:
    op.drop_index("ix_refund_orders_team_id", table_name="refund_orders")
    op.drop_column("refund_orders", "refunded_amount_inr")
    op.drop_column("refund_orders", "team_id")
