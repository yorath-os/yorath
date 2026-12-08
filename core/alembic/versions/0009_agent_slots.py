"""Agent slots and Deployment bindings (decision 48).

A Deployment gets its agent (one per Namespace), a status (``draft | active | degraded |
disabled``) instead of the ``enabled`` flag, a revision policy, the last activation check and the
mark of an admin change; ``deployment_bindings`` holds slot → resource. The model an agent used to
take from the ``agent_models`` setting becomes the binding of its ``model`` slot; a connected agent
without a choice is bound to ``local/default``. The headers of the agent files are migrated by the
update step (``yorath bootstrap``), not here: the files live outside the database.

Revision ID: 0009_agent_slots
Revises: 0008_namespaces
Create Date: 2026-11-28
"""

import json
import uuid

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0009_agent_slots"
down_revision = "0008_namespaces"
branch_labels = None
depends_on = None

STATUSES = ("draft", "active", "degraded", "disabled")
POLICIES = ("latest", "pinned")
KINDS = ("data_asset", "model_resource", "agent", "tool")
CONNECTED = ("openclaw", "hermes")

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
)
NEW_AUDIT_TYPES = (
    "deployment.created",
    "deployment.updated",
    "deployment.activated",
    "deployment.degraded",
    "deployment.disabled",
    "agent.migrated",
    "execution.rejected",
)


def _check(table: str, name: str, column: str, values: tuple[str, ...], valid: bool = True):
    listed = ", ".join(f"'{v}'" for v in values)
    op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS ck_{table}_{name}")
    op.execute(
        f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_{name} CHECK ({column} IN ({listed}))"
        + ("" if valid else " NOT VALID")
    )


def upgrade() -> None:
    op.add_column("deployments", sa.Column("agent_id", sa.Uuid(), nullable=True))
    op.execute(
        "UPDATE deployments d SET agent_id = r.agent_id FROM agent_revisions r "
        "WHERE r.id = d.agent_revision_id"
    )
    op.alter_column("deployments", "agent_id", nullable=False)
    op.create_foreign_key(
        "fk_deployments_agent_id_agents", "deployments", "agents", ["agent_id"], ["id"]
    )
    op.create_unique_constraint(
        "uq_deployments_agent_id_namespace_id", "deployments", ["agent_id", "namespace_id"]
    )
    op.add_column(
        "deployments",
        sa.Column("status", sa.String(32), server_default="draft", nullable=False),
    )
    _check("deployments", "deployment_status", "status", STATUSES)
    # a connected agent's Deployment was live while enabled; any other one is filled in by the
    # update step from agents/deployments.yaml and activated there
    op.execute(
        "UPDATE deployments d SET status = CASE WHEN d.enabled THEN 'active' ELSE 'disabled' END "
        "FROM agents a JOIN runtime_types t ON t.id = a.runtime_type_id "
        f"WHERE a.id = d.agent_id AND t.name IN {CONNECTED}"
    )
    op.drop_column("deployments", "enabled")
    op.add_column(
        "deployments",
        sa.Column("revision_policy", sa.String(32), server_default="latest", nullable=False),
    )
    _check("deployments", "revision_policy", "revision_policy", POLICIES)
    op.add_column(
        "deployments",
        sa.Column(
            "problems", postgresql.JSONB(astext_type=sa.Text()), server_default="[]",
            nullable=False,
        ),
    )  # fmt: skip
    op.add_column(
        "deployments", sa.Column("customized_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_table(
        "deployment_bindings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("deployment_id", sa.Uuid(), nullable=False),
        sa.Column("slot", sa.String(64), nullable=False),
        sa.Column("resource_kind", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=True),
        sa.Column("resource_name", sa.String(200), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["deployment_id"], ["deployments.id"], ondelete="CASCADE",
            name="fk_deployment_bindings_deployment_id_deployments",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_deployment_bindings"),
        sa.UniqueConstraint(
            "deployment_id", "slot", "position",
            name="uq_deployment_bindings_deployment_id_slot_position",
        ),
        sa.CheckConstraint(
            "(resource_id IS NULL) <> (resource_name IS NULL)",
            name="ck_deployment_bindings_one_reference",
        ),
    )  # fmt: skip
    _check("deployment_bindings", "binding_kind", "resource_kind", KINDS)

    # the agent's chosen model (field-fixes-0-7) becomes its model slot binding
    bind = op.get_bind()
    raw = bind.execute(
        sa.text("SELECT value FROM system_settings WHERE key = 'agent_models'")
    ).scalar()
    chosen: dict[str, str] = (json.loads(raw) if isinstance(raw, str) else raw) or {}
    rows = bind.execute(
        sa.text(
            "SELECT d.id, a.name, t.name FROM deployments d JOIN agents a ON a.id = d.agent_id "
            "JOIN runtime_types t ON t.id = a.runtime_type_id"
        )
    ).all()
    for deployment_id, agent, runtime in rows:
        model = chosen.get(agent) or ("local/default" if runtime in CONNECTED else None)
        model_id = (
            bind.execute(
                sa.text("SELECT id FROM model_resources WHERE name = :n"), {"n": model}
            ).scalar()
            if model
            else None
        )
        if model_id is None:
            continue
        bind.execute(
            sa.text(
                "INSERT INTO deployment_bindings (id, deployment_id, slot, resource_kind, "
                "resource_id, position) VALUES (:id, :d, 'model', 'model_resource', :m, 0)"
            ),
            {"id": uuid.uuid7(), "d": deployment_id, "m": model_id},
        )
    op.execute("DELETE FROM system_settings WHERE key = 'agent_models'")
    _check("audit_events", "audit_event_type", "event_type", AUDIT_TYPES + NEW_AUDIT_TYPES)


def downgrade() -> None:
    _check("audit_events", "audit_event_type", "event_type", AUDIT_TYPES, valid=False)
    bind = op.get_bind()
    chosen = dict(
        bind.execute(
            sa.text(
                "SELECT a.name, m.name FROM deployment_bindings b "
                "JOIN deployments d ON d.id = b.deployment_id JOIN agents a ON a.id = d.agent_id "
                "JOIN model_resources m ON m.id = b.resource_id "
                "WHERE b.slot = 'model' AND b.position = 0 AND d.namespace_id = "
                "'019ac000-0000-7000-8000-000000000001' AND m.name <> 'local/default'"
            )
        ).all()
    )
    if chosen:
        bind.execute(
            sa.text(
                "INSERT INTO system_settings (key, value, updated_at) "
                "VALUES ('agent_models', CAST(:v AS jsonb), now())"
            ),
            {"v": json.dumps(chosen)},
        )
    op.drop_table("deployment_bindings")
    op.drop_column("deployments", "customized_at")
    op.drop_column("deployments", "problems")
    op.execute("ALTER TABLE deployments DROP CONSTRAINT IF EXISTS ck_deployments_revision_policy")
    op.drop_column("deployments", "revision_policy")
    op.add_column(
        "deployments",
        sa.Column("enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.execute("UPDATE deployments SET enabled = status <> 'disabled'")
    op.execute("ALTER TABLE deployments DROP CONSTRAINT IF EXISTS ck_deployments_deployment_status")
    op.drop_column("deployments", "status")
    op.drop_constraint("uq_deployments_agent_id_namespace_id", "deployments", type_="unique")
    op.drop_constraint("fk_deployments_agent_id_agents", "deployments", type_="foreignkey")
    op.drop_column("deployments", "agent_id")
