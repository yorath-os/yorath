"""Tool catalog and Connections (decision 49).

``tool_providers`` and ``operations`` are installation resources; ``connections`` live in a
Namespace. The built-in provider ``yorath`` gets its operations (their schemas are filled from the
core's MCP servers at start). A slot binding of kind ``tool`` (a registry name) becomes a binding of
the catalog operation ``yorath.<name>``.

Revision ID: 0010_tool_catalog
Revises: 0009_agent_slots
Create Date: 2026-11-28
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0010_tool_catalog"
down_revision = "0009_agent_slots"
branch_labels = None
depends_on = None

BUILTIN_ID = "019ac000-0000-7000-8000-000000000010"
# name → (effect, offered to the model)
BUILTIN = {
    "search_docs": ("read", True),
    "read_doc": ("read", True),
    "query_records": ("read", True),
    "web_search": ("read", True),
    "ask_agent": ("read", True),
    "github": ("write", False),  # the GitHub App token of the sandbox, not an MCP tool
}
OLD_KINDS = ("data_asset", "model_resource", "agent", "tool")
KINDS = ("data_asset", "model_resource", "agent", "operation", "connection")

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
)
NEW_AUDIT_TYPES = (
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


def _check(table: str, name: str, column: str, values: tuple[str, ...], valid: bool = True):
    listed = ", ".join(f"'{v}'" for v in values)
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS ck_{table}_{name}")
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_{name} CHECK ({column} IN ({listed}))"
        + ("" if valid else " NOT VALID")
    )


def upgrade() -> None:
    op.create_table(
        "tool_providers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(40), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("url", sa.String(500), nullable=True),
        sa.Column("server_name", sa.String(200), nullable=True),
        sa.Column("server_version", sa.String(100), nullable=True),
        sa.Column("requires_connection", sa.Boolean(), nullable=False),
        sa.Column("config_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refresh_error", sa.String(500), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.principal_id"], name="fk_tool_providers_created_by_users"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_tool_providers"),
        sa.UniqueConstraint("name", name="uq_tool_providers_name"),
    )  # fmt: skip
    _check("tool_providers", "provider_kind", "kind", ("builtin", "external"))
    op.create_table(
        "operations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column(
            "input_schema", postgresql.JSONB(astext_type=sa.Text()), server_default="{}",
            nullable=False,
        ),
        sa.Column("output_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "annotations", postgresql.JSONB(astext_type=sa.Text()), server_default="{}",
            nullable=False,
        ),
        sa.Column("effect", sa.String(32), nullable=False),
        sa.Column("contract_version", sa.String(64), server_default="", nullable=False),
        sa.Column("confirmed_version", sa.String(64), nullable=True),
        sa.Column("confirmed_description", sa.Text(), nullable=True),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("offered", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"], ["tool_providers.id"], ondelete="CASCADE",
            name="fk_operations_provider_id_tool_providers",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_operations"),
        sa.UniqueConstraint("provider_id", "name", name="uq_operations_provider_id_name"),
    )  # fmt: skip
    _check("operations", "operation_effect", "effect", ("read", "write", "send"))
    _check(
        "operations", "operation_state", "state",
        ("pending", "confirmed", "contract_changed", "removed"),
    )  # fmt: skip
    op.create_table(
        "connections",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("namespace_id", sa.Uuid(), nullable=False),
        sa.Column("provider_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(63), nullable=False),
        sa.Column(
            "config", postgresql.JSONB(astext_type=sa.Text()), server_default="{}",
            nullable=False,
        ),
        sa.Column("secret_ref", sa.String(100), nullable=True),
        sa.Column(
            "allowed_operations", postgresql.ARRAY(sa.String(100)), server_default="{}",
            nullable=False,
        ),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["namespace_id"], ["namespaces.id"], name="fk_connections_namespace_id_namespaces"
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"], ["tool_providers.id"], name="fk_connections_provider_id_tool_providers"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.principal_id"], name="fk_connections_created_by_users"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_connections"),
        sa.UniqueConstraint("namespace_id", "name", name="uq_connections_namespace_id_name"),
    )  # fmt: skip

    bind = op.get_bind()
    bind.execute(
        sa.text(
            "INSERT INTO tool_providers (id, name, kind, requires_connection, enabled) "
            "VALUES (:id, 'yorath', 'builtin', false, true)"
        ),
        {"id": BUILTIN_ID},
    )
    ids: dict[str, uuid.UUID] = {}
    for name, (effect, offered) in BUILTIN.items():
        ids[name] = uuid.uuid7()
        bind.execute(
            sa.text(
                "INSERT INTO operations (id, provider_id, name, effect, state, offered) "
                "VALUES (:id, :p, :n, :e, 'confirmed', :o)"
            ),
            {"id": ids[name], "p": BUILTIN_ID, "n": name, "e": effect, "o": offered},
        )
    # a tool slot bound to a registry name is bound to the catalog operation of that name
    _check("deployment_bindings", "binding_kind", "resource_kind", OLD_KINDS + KINDS)
    for name, operation_id in ids.items():
        bind.execute(
            sa.text(
                "UPDATE deployment_bindings SET resource_kind = 'operation', resource_id = :id, "
                "resource_name = NULL WHERE resource_kind = 'tool' AND resource_name = :n"
            ),
            {"id": operation_id, "n": name},
        )
    op.execute("DELETE FROM deployment_bindings WHERE resource_kind = 'tool'")
    _check("deployment_bindings", "binding_kind", "resource_kind", KINDS)
    _check("audit_events", "audit_event_type", "event_type", AUDIT_TYPES + NEW_AUDIT_TYPES)


def downgrade() -> None:
    _check("audit_events", "audit_event_type", "event_type", AUDIT_TYPES, valid=False)
    _check("deployment_bindings", "binding_kind", "resource_kind", OLD_KINDS + KINDS)
    op.execute(
        "UPDATE deployment_bindings b SET resource_kind = 'tool', resource_name = o.name, "
        "resource_id = NULL FROM operations o WHERE b.resource_kind = 'operation' "
        f"AND o.id = b.resource_id AND o.provider_id = '{BUILTIN_ID}'"
    )
    op.execute("DELETE FROM deployment_bindings WHERE resource_kind IN ('operation', 'connection')")
    _check("deployment_bindings", "binding_kind", "resource_kind", OLD_KINDS)
    op.execute("DELETE FROM secrets WHERE name LIKE 'connection/%'")
    op.drop_table("connections")
    op.drop_table("operations")
    op.drop_table("tool_providers")
