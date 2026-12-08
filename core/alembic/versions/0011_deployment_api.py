"""Deployment keys and the operations API for external workflows (decision 50).

``deployment_keys`` holds the sha256 of the keys a workflow outside Yorath calls with;
``idempotency_records`` the outcome of a ``write`` or ``send`` call by its ``Idempotency-Key``.
An Execution gets the fields of an external run (trigger ``external``): its key, correlation id,
claimed context, source address, last call and the closed run before it. A Deployment gets the
class ceiling of its external runtime, a Runtime Type the ceiling the owner sets (``dify`` and
``external`` are new, ``internal`` by default), a Connection the class of what it returns
(existing ones get ``confidential``), and a service account may belong to one Deployment.

Revision ID: 0011_deployment_api
Revises: 0010_tool_catalog
Create Date: 2026-11-28
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0011_deployment_api"
down_revision = "0010_tool_catalog"
branch_labels = None
depends_on = None

CLASSES = ("public", "internal", "confidential", "restricted")
TRIGGERS = ("user_message", "agent_call", "event", "schedule", "api")
RUNTIMES = (("dify", "Dify"), ("external", "External workflow"))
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
    "namespace.created",
    "namespace.updated",
    "namespace.member_added",
    "namespace.member_removed",
    "namespace.denied",
    "grant.created",
    "grant.revoked",
    "deployment.created",
    "deployment.updated",
    "deployment.activated",
    "deployment.degraded",
    "deployment.disabled",
    "agent.migrated",
    "execution.rejected",
    "tool_provider.registered",
    "tool_provider.refreshed",
    "tool_provider.disabled",
    "tool_provider.enabled",
    "tool_provider.removed",
    "operation.confirmed",
    "operation.disabled",
    "operation.enabled",
    "operation.contract_updated",
    "operation.contract_changed",
    "connection.created",
    "connection.updated",
    "connection.disabled",
    "connection.enabled",
)
NEW_AUDIT_TYPES = (
    "deployment.key_created",
    "deployment.key_revoked",
    "request.unexpected_scope",
    "tool.replayed",
    "runtime.updated",
)


def _check(table: str, name: str, column: str, values: tuple[str, ...], valid: bool = True):
    listed = ", ".join(f"'{v}'" for v in values)
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS ck_{table}_{name}")
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_{name} CHECK ({column} IN ({listed}))"
        + ("" if valid else " NOT VALID")
    )


def _class_column(table: str, column: str, *, nullable: bool = True, default: str | None = None):
    op.add_column(
        table,
        sa.Column(column, sa.String(32), nullable=nullable,
                  server_default=sa.text(f"'{default}'") if default else None),
    )  # fmt: skip
    if default:
        op.alter_column(table, column, server_default=None)
    listed = ", ".join(f"'{v}'" for v in CLASSES)
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_{column}_data_class "
        f"CHECK ({column} IN ({listed}))"
    )


def upgrade() -> None:
    _class_column("runtime_types", "max_data_class")
    bind = op.get_bind()
    for name, display in RUNTIMES:
        bind.execute(
            sa.text(
                "INSERT INTO runtime_types (id, name, display_name, max_data_class) "
                "VALUES (:id, :n, :d, 'internal')"
            ),
            {"id": uuid.uuid7(), "n": name, "d": display},
        )
    _class_column("deployments", "external_data_class")
    _class_column("connections", "data_class", nullable=False, default="confidential")

    op.create_table(
        "deployment_keys",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("prefix", sa.String(32), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_from", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"], ["deployments.id"], ondelete="CASCADE",
            name="fk_deployment_keys_deployment_id_deployments",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.principal_id"], name="fk_deployment_keys_created_by_users"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_deployment_keys"),
        sa.UniqueConstraint("key_hash", name="uq_deployment_keys_key_hash"),
    )  # fmt: skip
    op.create_index("ix_deployment_keys_deployment", "deployment_keys", ["deployment_id"])

    _check("executions", "execution_trigger", "trigger", TRIGGERS + ("external",))
    op.add_column("executions", sa.Column("deployment_key_id", sa.Uuid(), nullable=True))
    op.add_column("executions", sa.Column("correlation_id", sa.String(128), nullable=True))
    op.add_column(
        "executions",
        sa.Column("claimed_context", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("executions", sa.Column("source_address", sa.String(64), nullable=True))
    op.add_column(
        "executions", sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("executions", sa.Column("previous_execution_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_executions_deployment_key_id_deployment_keys", "executions", "deployment_keys",
        ["deployment_key_id"], ["id"], ondelete="SET NULL",
    )  # fmt: skip
    op.create_foreign_key(
        "fk_executions_previous_execution_id_executions", "executions", "executions",
        ["previous_execution_id"], ["id"],
    )  # fmt: skip
    op.create_index(
        "uq_executions_open_run", "executions", ["deployment_id", "correlation_id"], unique=True,
        postgresql_where=sa.text("correlation_id IS NOT NULL AND finished_at IS NULL"),
    )  # fmt: skip
    op.create_index(
        "ix_executions_external_open", "executions", ["last_activity_at"],
        postgresql_where=sa.text("trigger = 'external' AND finished_at IS NULL"),
    )  # fmt: skip

    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("execution_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["deployment_id"], ["deployments.id"], ondelete="CASCADE",
            name="fk_idempotency_records_deployment_id_deployments",
        ),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["operations.id"], ondelete="CASCADE",
            name="fk_idempotency_records_operation_id_operations",
        ),
        sa.ForeignKeyConstraint(
            ["execution_id"], ["executions.id"],
            name="fk_idempotency_records_execution_id_executions",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_idempotency_records"),
        sa.UniqueConstraint(
            "deployment_id", "operation_id", "key",
            name="uq_idempotency_records_deployment_id_operation_id_key",
        ),
    )  # fmt: skip
    _check("idempotency_records", "idempotency_state", "state", ("in_progress", "done", "unknown"))

    op.drop_constraint("uq_service_accounts_agent_id", "service_accounts", type_="unique")
    op.add_column("service_accounts", sa.Column("deployment_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_service_accounts_deployment_id_deployments", "service_accounts", "deployments",
        ["deployment_id"], ["id"], ondelete="CASCADE",
    )  # fmt: skip
    op.create_unique_constraint(
        "uq_service_accounts_deployment_id", "service_accounts", ["deployment_id"]
    )
    op.create_index(
        "uq_service_accounts_agent", "service_accounts", ["agent_id"], unique=True,
        postgresql_where=sa.text("deployment_id IS NULL"),
    )  # fmt: skip
    _check("audit_events", "audit_event_type", "event_type", AUDIT_TYPES + NEW_AUDIT_TYPES)


def downgrade() -> None:
    _check("audit_events", "audit_event_type", "event_type", AUDIT_TYPES, valid=False)
    # the accounts of Deployments go with their principals
    op.execute("DELETE FROM service_accounts WHERE deployment_id IS NOT NULL")
    op.drop_index("uq_service_accounts_agent", table_name="service_accounts")
    op.drop_constraint("uq_service_accounts_deployment_id", "service_accounts", type_="unique")
    op.drop_constraint(
        "fk_service_accounts_deployment_id_deployments", "service_accounts", type_="foreignkey"
    )
    op.drop_column("service_accounts", "deployment_id")
    op.create_unique_constraint("uq_service_accounts_agent_id", "service_accounts", ["agent_id"])
    op.drop_table("idempotency_records")
    op.drop_index("ix_executions_external_open", table_name="executions")
    op.drop_index("uq_executions_open_run", table_name="executions")
    op.drop_constraint(
        "fk_executions_previous_execution_id_executions", "executions", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_executions_deployment_key_id_deployment_keys", "executions", type_="foreignkey"
    )
    for column in ("previous_execution_id", "last_activity_at", "source_address",
                   "claimed_context", "correlation_id", "deployment_key_id"):  # fmt: skip
        op.drop_column("executions", column)
    _check("executions", "execution_trigger", "trigger", TRIGGERS, valid=False)
    op.drop_table("deployment_keys")
    op.drop_column("connections", "data_class")
    op.drop_column("deployments", "external_data_class")
    op.execute(
        "DELETE FROM runtime_types WHERE name IN ('dify', 'external') AND NOT EXISTS "
        "(SELECT 1 FROM agents a WHERE a.runtime_type_id = runtime_types.id)"
    )
    op.drop_column("runtime_types", "max_data_class")
