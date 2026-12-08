"""Namespace egress gateway (decision 51): Egress Resources, resource requests, gateway fields.

``egress_resources`` and ``egress_requests`` belong to a Namespace. A Namespace gets the gateway
mode (``off`` for every existing one: nothing changes until an admin turns it on), the sha256 of
its token and of the gateway key, and what the node agent reports of the gateway container.
``egress_flows`` gets the Namespace and the resource of a gateway row.

Revision ID: 0012_namespace_egress
Revises: 0011_deployment_api
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0012_namespace_egress"
down_revision = "0011_deployment_api"
branch_labels = None
depends_on = None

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
    "deployment.key_created",
    "deployment.key_revoked",
    "request.unexpected_scope",
    "tool.replayed",
    "runtime.updated",
)
NEW_AUDIT_TYPES = (
    "egress.learned",
    "egress.failed",
    "egress.resource_created",
    "egress.resource_updated",
    "egress.resource_disabled",
    "egress.resource_enabled",
    "egress.resource_deleted",
    "egress.mode_changed",
    "egress.token_rotated",
    "egress.request_approved",
    "egress.request_dismissed",
    "egress.gateway_denied",
)
PROTOCOLS = ("http", "imap", "pop3", "smtp")


def _check(table: str, name: str, column: str, values: tuple[str, ...], valid: bool = True):
    listed = ", ".join(f"'{v}'" for v in values)
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS ck_{table}_{name}")
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_{name} CHECK ({column} IN ({listed}))"
        + ("" if valid else " NOT VALID")
    )


def _created_at() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.add_column(
        "namespaces",
        sa.Column("egress_mode", sa.String(32), nullable=False, server_default="off"),
    )
    _check("namespaces", "egress_mode", "egress_mode", ("off", "enforce", "learn"))
    op.add_column("namespaces", sa.Column("egress_token_hash", sa.String(64), nullable=True))
    op.add_column("namespaces", sa.Column("egress_key_hash", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_namespaces_egress_key_hash", "namespaces", ["egress_key_hash"])
    op.add_column("namespaces", sa.Column("egress_ca", sa.Text(), nullable=True))
    op.add_column("namespaces", sa.Column("egress_state", sa.String(32), nullable=True))
    op.add_column(
        "namespaces", sa.Column("egress_reported_at", sa.DateTime(timezone=True), nullable=True)
    )

    op.create_table(
        "egress_resources",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("namespace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(63), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("protocol", sa.String(32), nullable=False),
        sa.Column(
            "hosts", postgresql.ARRAY(sa.String(255)), server_default="{}", nullable=False
        ),
        sa.Column("upstream", sa.String(500), nullable=True),
        sa.Column("listen_port", sa.Integer(), nullable=True),
        sa.Column("auth_scheme", sa.String(32), nullable=False),
        sa.Column("auth_header", sa.String(100), nullable=True),
        sa.Column("auth_prefix", sa.String(100), nullable=True),
        sa.Column("secret_ref", sa.String(100), nullable=True),
        sa.Column("access", sa.String(32), nullable=False),
        sa.Column(
            "paths", postgresql.ARRAY(sa.String(255)), server_default="{}", nullable=False
        ),
        sa.Column("managed", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("template", sa.String(63), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["namespace_id"], ["namespaces.id"],
            name="fk_egress_resources_namespace_id_namespaces",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.principal_id"], name="fk_egress_resources_created_by_users"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_egress_resources"),
        sa.UniqueConstraint("namespace_id", "name", name="uq_egress_resources_namespace_id_name"),
    )  # fmt: skip
    _check(
        "egress_resources", "egress_group", "kind",
        ("local_data", "local_model", "external_service"),
    )  # fmt: skip
    _check("egress_resources", "egress_protocol", "protocol", PROTOCOLS)
    _check(
        "egress_resources", "egress_auth_scheme", "auth_scheme",
        ("none", "bearer", "basic", "header"),
    )  # fmt: skip
    _check("egress_resources", "egress_access", "access", ("read", "write"))

    op.create_table(
        "egress_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("namespace_id", sa.Uuid(), nullable=False),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("protocol", sa.String(32), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("hits", sa.Integer(), server_default="0", nullable=False),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["namespace_id"], ["namespaces.id"],
            name="fk_egress_requests_namespace_id_namespaces",
        ),
        sa.ForeignKeyConstraint(
            ["resource_id"], ["egress_resources.id"], ondelete="SET NULL",
            name="fk_egress_requests_resource_id_egress_resources",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by"], ["users.principal_id"], name="fk_egress_requests_decided_by_users"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_egress_requests"),
        sa.UniqueConstraint(
            "namespace_id", "host", "port", name="uq_egress_requests_namespace_id_host_port"
        ),
    )  # fmt: skip
    _check("egress_requests", "egress_protocol", "protocol", PROTOCOLS)
    _check(
        "egress_requests", "egress_request_state", "state",
        ("pending", "learned", "approved", "dismissed"),
    )  # fmt: skip

    op.add_column("egress_flows", sa.Column("namespace_id", sa.Uuid(), nullable=True))
    op.add_column("egress_flows", sa.Column("resource", sa.String(63), nullable=True))
    _check("audit_events", "audit_event_type", "event_type", AUDIT_TYPES + NEW_AUDIT_TYPES)


def downgrade() -> None:
    _check("audit_events", "audit_event_type", "event_type", AUDIT_TYPES, valid=False)
    op.execute("DELETE FROM egress_flows WHERE namespace_id IS NOT NULL")
    op.drop_column("egress_flows", "resource")
    op.drop_column("egress_flows", "namespace_id")
    op.drop_table("egress_requests")
    op.execute("DELETE FROM secrets WHERE name LIKE 'egress/%'")
    op.drop_table("egress_resources")
    op.drop_constraint("uq_namespaces_egress_key_hash", "namespaces", type_="unique")
    for column in ("egress_reported_at", "egress_state", "egress_ca", "egress_key_hash",
                   "egress_token_hash", "egress_mode"):  # fmt: skip
        op.drop_column("namespaces", column)
