"""Agent ≠ Agent Revision ≠ Deployment ≠ Instance (invariant 1, decision 25)."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, Text, UniqueConstraint, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from yorath.control.model.governance import DataClass
from yorath.db import Base, CreatedAt, UUIDPk, enum_column


class Hosting(StrEnum):
    MANAGED = "managed"
    EXTERNAL = "external"


class AgentMode(StrEnum):
    DELEGATED = "delegated"
    AUTONOMOUS = "autonomous"


class Agent(UUIDPk, CreatedAt, Base):
    """A logical business function; the owner means responsibility, not authorization."""

    __tablename__ = "agents"

    name: Mapped[str] = mapped_column(String(100), unique=True)
    display_name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
    hosting: Mapped[Hosting] = mapped_column(enum_column(Hosting, "hosting"))
    mode: Mapped[AgentMode] = mapped_column(enum_column(AgentMode, "agent_mode"))
    runtime_type_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("runtime_types.id"))
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())

    revisions: Mapped[list[AgentRevision]] = relationship(
        back_populates="agent", order_by="AgentRevision.revision_no"
    )


class AgentRevision(UUIDPk, CreatedAt, Base):
    """Snapshot of an md file from ``agents/``: path, sha256, parsed header. No text is stored."""

    __tablename__ = "agent_revisions"
    __table_args__ = (UniqueConstraint("agent_id", "revision_no"),)

    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id"))
    revision_no: Mapped[int]
    path: Mapped[str] = mapped_column(String(500))
    content_sha256: Mapped[str] = mapped_column(String(64))
    front_matter: Mapped[dict[str, Any]] = mapped_column(JSONB)

    agent: Mapped[Agent] = relationship(back_populates="revisions")


class DeploymentStatus(StrEnum):
    """``draft`` until the activation check passes; ``degraded`` when a recheck of an active one
    finds a problem (it starts no new Execution); ``disabled`` by an admin."""

    DRAFT = "draft"
    ACTIVE = "active"
    DEGRADED = "degraded"
    DISABLED = "disabled"


class RevisionPolicy(StrEnum):
    LATEST = "latest"  # follows a new revision of the agent file
    PINNED = "pinned"  # the revision changes only by an admin


class Deployment(UUIDPk, CreatedAt, Base):
    """Desired state in a Namespace: revision, slot bindings, cluster, instance count; not bound to
    a Runtime Installation. The run permissions come from its bindings (decision 48)."""

    __tablename__ = "deployments"
    # one Deployment of an agent per Namespace (agent-slots-and-bindings)
    __table_args__ = (UniqueConstraint("agent_id", "namespace_id"),)

    namespace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("namespaces.id"))
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id"))
    agent_revision_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_revisions.id"))
    cluster_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("clusters.id"))
    status: Mapped[DeploymentStatus] = mapped_column(
        enum_column(DeploymentStatus, "deployment_status"), default=DeploymentStatus.DRAFT
    )
    revision_policy: Mapped[RevisionPolicy] = mapped_column(
        enum_column(RevisionPolicy, "revision_policy"), default=RevisionPolicy.LATEST
    )
    # the last activation check: [{slot, code, detail}]; empty means no problem
    problems: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    # set when an admin changes the Deployment: the distribution's agents/deployments.yaml no
    # longer fills it in
    customized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    desired_instances: Mapped[int] = mapped_column(default=1, server_default="1")
    budget: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # connected agent (change connected-agents): internet, own version (None means the verified
    # one from the manifest), bot token sha256 (one bot, one agent), other channel settings
    network_enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    runtime_version: Mapped[str | None] = mapped_column(String(100))
    channel_hash: Mapped[str | None] = mapped_column(String(64))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    # an external runtime (``dify``, ``external``): the highest class the admin lets out to it,
    # never above the ceiling of its Runtime Type; NULL for the runtimes Yorath runs itself
    external_data_class: Mapped[DataClass | None] = mapped_column(
        enum_column(DataClass, "data_class")
    )
    # the node the agent runs on (change cluster-nodes); NULL means the main node
    node_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("nodes.id"))

    agent_revision: Mapped[AgentRevision] = relationship()

    @property
    def live(self) -> bool:
        """Starts new Executions: active and not degraded or disabled."""
        return self.status is DeploymentStatus.ACTIVE


class BindingKind(StrEnum):
    DATA_ASSET = "data_asset"
    MODEL_RESOURCE = "model_resource"
    AGENT = "agent"
    OPERATION = "operation"  # an Operation of the tool catalog (a slot of kind tool)
    CONNECTION = "connection"  # a Connection of the Namespace (kind channel, or tool with one)


class DeploymentBinding(UUIDPk, Base):
    """Slot → resource of the Deployment's Namespace (own or granted). A data source, a model, an
    agent, an Operation or a Connection is referenced by id; ``local/*`` (every local chat model)
    is a model binding by name."""

    __tablename__ = "deployment_bindings"
    __table_args__ = (
        UniqueConstraint("deployment_id", "slot", "position"),
        CheckConstraint("(resource_id IS NULL) <> (resource_name IS NULL)", name="one_reference"),
    )

    deployment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("deployments.id", ondelete="CASCADE")
    )
    slot: Mapped[str] = mapped_column(String(64))
    resource_kind: Mapped[BindingKind] = mapped_column(enum_column(BindingKind, "binding_kind"))
    resource_id: Mapped[uuid.UUID | None]
    resource_name: Mapped[str | None] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(default=0)


class InstanceStatus(StrEnum):
    STARTING = "starting"
    RUNNING = "running"
    STOPPED = "stopped"
    FAILED = "failed"
    LOST = "lost"  # node without a heartbeat (change cluster-nodes)


class Instance(UUIDPk, CreatedAt, Base):
    """One running process or container; the runtime installation is chosen here."""

    __tablename__ = "instances"

    deployment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("deployments.id"))
    node_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("nodes.id"))
    runtime_installation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("runtime_installations.id")
    )
    status: Mapped[InstanceStatus] = mapped_column(enum_column(InstanceStatus, "instance_status"))
    external_ref: Mapped[str | None] = mapped_column(String(200))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_detail: Mapped[str | None] = mapped_column(String(500))
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # channel checks as the node sees them, {"telegram": {...}} (change telegram-check)
    channels: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    deployment: Mapped[Deployment] = relationship()
