"""Namespaces (decision 47): the isolation boundary of resources, membership, grants.

Creates ``namespaces`` with the ``default`` row, ``namespace_members`` and ``resource_grants``; adds
a mandatory ``namespace_id`` to the Namespace resources and the journal and fills it with
``default``; ``model_resources.namespace_id`` stays NULL (an installation resource). Every existing
model is granted to ``default`` for ``invoke`` and every user except the owner becomes a member of
``default`` without roles, so an updated installation works as before. Source and policy names
become unique per Namespace.

The journal is append-only: its trigger is disabled only for the fill of the new column.

Revision ID: 0008_namespaces
Revises: 0007_current_node_name
Create Date: 2026-11-28
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0008_namespaces"
down_revision = "0007_current_node_name"
branch_labels = None
depends_on = None

DEFAULT_ID = "019ac000-0000-7000-8000-000000000001"  # DEFAULT_NAMESPACE_ID of the model

# namespace_id NOT NULL with a foreign key
SCOPED = (
    "data_assets",
    "deployments",
    "executions",
    "policies",
    "api_keys",
    "audit_events",
    "trace_spans",
    "conversations",
)

AUDIT_TYPES = (
    "execution.started",
    "execution.finished",
    "tool.called",
    "data.accessed",
    "policy.denied",
    "agent.invoked",
    "llm.called",
    "secret.issued",
    "secret.revoked",
    "egress.allowed",
    "egress.blocked",
    "sandbox.started",
    "sandbox.stopped",
    "outcome.recorded",
    "auth.login",
    "auth.login_failed",
    "auth.logout",
    "user.created",
    "user.updated",
    "document.uploaded",
    "document.deleted",
    "agent.updated",
    "agent.created",
    "installation.restored",
    "model.registered",
    "egress.unprotected",
    "egress.restored",
    "agent.connected",
    "agent.disconnected",
    "agent.removed",
    "agent.channel_changed",
    "agent.network_changed",
    "agent.version_changed",
    "node.joined",
    "node.approved",
    "node.revoked",
    "node.lost",
    "node.back",
    "model.placed",
    "model.removed",
    "node.classes_changed",
    "model.moved",
    "node.over_limit",
    "api_key.models_changed",
    "agent.model_changed",
    "agent.restarted",
    "model.default_switched",
)
NEW_AUDIT_TYPES = (
    "namespace.created",
    "namespace.updated",
    "namespace.member_added",
    "namespace.member_removed",
    "namespace.denied",
    "grant.created",
    "grant.revoked",
)


def _audit_check(types: tuple[str, ...], *, valid: bool = True) -> None:
    values = ", ".join(f"'{t}'" for t in types)
    op.execute(
        "ALTER TABLE audit_events DROP CONSTRAINT IF EXISTS ck_audit_events_audit_event_type"
    )
    op.execute(
        "ALTER TABLE audit_events ADD CONSTRAINT ck_audit_events_audit_event_type "
        f"CHECK (event_type IN ({values}))" + ("" if valid else " NOT VALID")
    )


def upgrade() -> None:
    op.create_table(
        "namespaces",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(63), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.principal_id"], name="fk_namespaces_created_by_users"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_namespaces"),
        sa.UniqueConstraint("name", name="uq_namespaces_name"),
    )
    op.execute(f"INSERT INTO namespaces (id, name) VALUES ('{DEFAULT_ID}', 'default')")
    op.create_table(
        "namespace_members",
        sa.Column("namespace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "roles", postgresql.ARRAY(sa.String(32)), server_default="{}", nullable=False
        ),
        sa.Column("added_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["namespace_id"], ["namespaces.id"],
            name="fk_namespace_members_namespace_id_namespaces",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.principal_id"], name="fk_namespace_members_user_id_users"
        ),
        sa.ForeignKeyConstraint(
            ["added_by"], ["users.principal_id"], name="fk_namespace_members_added_by_users"
        ),
        sa.PrimaryKeyConstraint("namespace_id", "user_id", name="pk_namespace_members"),
    )  # fmt: skip
    op.create_table(
        "resource_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("resource_kind", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("to_namespace_id", sa.Uuid(), nullable=False),
        sa.Column("operations", postgresql.ARRAY(sa.String(32)), nullable=False),
        sa.Column("granted_by", sa.Uuid(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["to_namespace_id"], ["namespaces.id"],
            name="fk_resource_grants_to_namespace_id_namespaces",
        ),
        sa.ForeignKeyConstraint(
            ["granted_by"], ["users.principal_id"], name="fk_resource_grants_granted_by_users"
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by"], ["users.principal_id"], name="fk_resource_grants_revoked_by_users"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_resource_grants"),
    )  # fmt: skip
    op.create_index(
        "ix_resource_grants_target", "resource_grants",
        ["to_namespace_id", "resource_kind", "resource_id"],
    )  # fmt: skip
    op.create_index(
        "uq_resource_grants_live", "resource_grants",
        ["resource_kind", "resource_id", "to_namespace_id"],
        unique=True, postgresql_where=sa.text("revoked_at IS NULL"),
    )  # fmt: skip

    op.execute("ALTER TABLE audit_events DISABLE TRIGGER audit_events_immutable")
    # rows written by a later version before a downgrade keep their event types: the fill must not
    # re-check them against this revision's list
    op.execute("ALTER TABLE audit_events DROP CONSTRAINT ck_audit_events_audit_event_type")
    for table in SCOPED:
        op.add_column(table, sa.Column("namespace_id", sa.Uuid(), nullable=True))
        op.execute(f"UPDATE {table} SET namespace_id = '{DEFAULT_ID}'")
        op.alter_column(table, "namespace_id", nullable=False)
        op.create_foreign_key(
            f"fk_{table}_namespace_id_namespaces", table, "namespaces", ["namespace_id"], ["id"]
        )
    op.execute("ALTER TABLE audit_events ENABLE TRIGGER audit_events_immutable")
    op.add_column("model_resources", sa.Column("namespace_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_model_resources_namespace_id_namespaces",
        "model_resources", "namespaces", ["namespace_id"], ["id"],
    )  # fmt: skip
    op.create_index(
        "ix_audit_events_namespace_occurred", "audit_events", ["namespace_id", "occurred_at"]
    )
    op.create_index(
        "ix_trace_spans_namespace_started", "trace_spans", ["namespace_id", "started_at"]
    )

    op.drop_constraint("uq_data_assets_name", "data_assets", type_="unique")
    op.create_unique_constraint(
        "uq_data_assets_namespace_id_name", "data_assets", ["namespace_id", "name"]
    )
    op.drop_constraint("uq_policies_name", "policies", type_="unique")
    op.create_unique_constraint(
        "uq_policies_namespace_id_name", "policies", ["namespace_id", "name"]
    )

    bind = op.get_bind()
    models = bind.execute(sa.text("SELECT id FROM model_resources")).scalars().all()
    for model_id in models:
        bind.execute(
            sa.text(
                "INSERT INTO resource_grants (id, resource_kind, resource_id, to_namespace_id, "
                "operations) VALUES (:id, 'model_resource', :model, :ns, ARRAY['invoke'])"
            ),
            {"id": uuid.uuid7(), "model": model_id, "ns": DEFAULT_ID},
        )
    op.execute(
        "INSERT INTO namespace_members (namespace_id, user_id) "
        f"SELECT '{DEFAULT_ID}', principal_id FROM users WHERE role <> 'owner'"
    )
    # NOT VALID: a later revision validates the full list
    _audit_check(AUDIT_TYPES + NEW_AUDIT_TYPES, valid=False)


def downgrade() -> None:
    # A source or policy name reused in another Namespace makes the old unique constraint fail
    # atomically: restore the pre-update backup in that case.
    _audit_check(AUDIT_TYPES, valid=False)
    op.drop_constraint("uq_policies_namespace_id_name", "policies", type_="unique")
    op.create_unique_constraint("uq_policies_name", "policies", ["name"])
    op.drop_constraint("uq_data_assets_namespace_id_name", "data_assets", type_="unique")
    op.create_unique_constraint("uq_data_assets_name", "data_assets", ["name"])
    op.drop_index("ix_trace_spans_namespace_started", table_name="trace_spans")
    op.drop_index("ix_audit_events_namespace_occurred", table_name="audit_events")
    op.drop_constraint(
        "fk_model_resources_namespace_id_namespaces", "model_resources", type_="foreignkey"
    )
    op.drop_column("model_resources", "namespace_id")
    for table in SCOPED:
        op.drop_constraint(f"fk_{table}_namespace_id_namespaces", table, type_="foreignkey")
        op.drop_column(table, "namespace_id")
    op.drop_index("uq_resource_grants_live", table_name="resource_grants")
    op.drop_index("ix_resource_grants_target", table_name="resource_grants")
    op.drop_table("resource_grants")
    op.drop_table("namespace_members")
    op.drop_table("namespaces")
