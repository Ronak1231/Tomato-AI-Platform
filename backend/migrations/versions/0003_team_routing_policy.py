"""Per-team routing policy.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("teams", sa.Column("routing_policy", sa.String(16)))
    op.create_check_constraint(
        "ck_teams_routing_policy", "teams", "routing_policy IN ('cheapest', 'fastest', 'best')"
    )
    # A team has a default or a routing policy, never both.
    op.create_check_constraint(
        "ck_teams_policy_or_default",
        "teams",
        "routing_policy IS NULL OR (default_provider IS NULL AND default_model IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_teams_policy_or_default", "teams", type_="check")
    op.drop_constraint("ck_teams_routing_policy", "teams", type_="check")
    op.drop_column("teams", "routing_policy")
