"""Reserve node names for current registrations and retain revoked rows.

Revision ID: 0007_current_node_name
Revises: 0006_key_models
"""

import sqlalchemy as sa

from alembic import op

revision = "0007_current_node_name"
down_revision = "0006_key_models"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_nodes_current_name", "nodes", ["name"], unique=True,
        postgresql_where=sa.text("status <> 'revoked'"),
    )  # fmt: skip
    op.drop_constraint("uq_nodes_name", "nodes", type_="unique")


def downgrade() -> None:
    # If the name has been reused, restoring the old constraint fails atomically. Restore the
    # pre-update backup in that case so a downgrade never silently changes node history.
    op.create_unique_constraint("uq_nodes_name", "nodes", ["name"])
    op.drop_index("uq_nodes_current_name", table_name="nodes")
