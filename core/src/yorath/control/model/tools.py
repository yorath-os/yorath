"""Tool catalog (decision 49): Tool Provider → Operation, and Connection in a Namespace.

A Tool Provider is an MCP server: the built-in ``yorath`` (servers inside the core) or an external
one at a Streamable HTTP address. It is an installation resource that only the ``owner`` manages;
registering it gives no Deployment anything. An Operation is one MCP tool of a provider with its
contract (the schemas of ``tools/list``) and kind of effect. A Connection is a configured mailbox,
queue or account of a provider in one Namespace: settings, a reference to its secret in the secret
store and the operations it allows.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, true
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from yorath.control.model.governance import DataClass
from yorath.db import Base, CreatedAt, UUIDPk, enum_column

BUILTIN_PROVIDER = "yorath"
# the built-in provider exists on every installation from migration 0010 on, with this fixed id
BUILTIN_PROVIDER_ID = uuid.UUID("019ac000-0000-7000-8000-000000000010")
# a provider name is part of the tool name the model sees (``<provider>__<operation>``): the
# OpenAI tool name allows letters, digits, ``_`` and ``-`` only
PROVIDER_NAME = r"^[a-z][a-z0-9_]{0,39}$"
CONNECTION_NAME = r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$"


class ProviderKind(StrEnum):
    BUILTIN = "builtin"  # MCP servers inside the core process
    EXTERNAL = "external"  # an MCP server at a Streamable HTTP address


class Effect(StrEnum):
    """What a call does outside: reads, changes a system, or sends a message to a person."""

    READ = "read"
    WRITE = "write"
    SEND = "send"


class OperationState(StrEnum):
    PENDING = "pending"  # registered, the owner has not confirmed its description and effect
    CONFIRMED = "confirmed"
    CONTRACT_CHANGED = "contract_changed"  # an incompatible schema or a new description
    REMOVED = "removed"  # the server no longer lists it


class ToolProvider(UUIDPk, CreatedAt, Base):
    __tablename__ = "tool_providers"

    name: Mapped[str] = mapped_column(String(40), unique=True)
    kind: Mapped[ProviderKind] = mapped_column(enum_column(ProviderKind, "provider_kind"))
    url: Mapped[str | None] = mapped_column(String(500))
    # serverInfo of the MCP server: its name and version as it reports them
    server_name: Mapped[str | None] = mapped_column(String(200))
    server_version: Mapped[str | None] = mapped_column(String(100))
    # a call needs a Connection of the Namespace (a mailbox, a queue); declared at registration
    requires_connection: Mapped[bool] = mapped_column(default=False)
    # JSON Schema of the Connection settings (``config``); none means any object
    config_schema: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
    refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # the last refresh that could not reach the server; calls still go there
    refresh_error: Mapped[str | None] = mapped_column(String(500))


class Operation(UUIDPk, CreatedAt, Base):
    """One MCP tool of a provider. ``contract_version`` is the sha256 of its schemas;
    ``confirmed_version`` the one the owner accepted (a built-in operation is accepted by the
    release that ships it)."""

    __tablename__ = "operations"
    __table_args__ = (UniqueConstraint("provider_id", "name"),)

    provider_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tool_providers.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    input_schema: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    output_schema: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    annotations: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    effect: Mapped[Effect] = mapped_column(enum_column(Effect, "operation_effect"))
    contract_version: Mapped[str] = mapped_column(String(64), default="", server_default="")
    confirmed_version: Mapped[str | None] = mapped_column(String(64))
    # the description the owner confirmed: a new one needs confirming like a schema change
    confirmed_description: Mapped[str | None] = mapped_column(Text)
    state: Mapped[OperationState] = mapped_column(
        enum_column(OperationState, "operation_state"), default=OperationState.PENDING
    )
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    # a built-in operation the core performs without an MCP tool (the sandbox GitHub token)
    offered: Mapped[bool] = mapped_column(default=True, server_default=true())


class Connection(UUIDPk, CreatedAt, Base):
    """A mailbox, queue or account of a provider in one Namespace. ``config`` holds no secret;
    the secret lives in the secret store under ``secret_ref``."""

    __tablename__ = "connections"
    __table_args__ = (UniqueConstraint("namespace_id", "name"),)

    namespace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("namespaces.id"))
    provider_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tool_providers.id"))
    name: Mapped[str] = mapped_column(String(63))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    secret_ref: Mapped[str | None] = mapped_column(String(100))
    # operation names of the provider the Connection allows; empty allows none
    allowed_operations: Mapped[list[str]] = mapped_column(
        ARRAY(String(100)), default=list, server_default="{}"
    )
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    # the class of what any operation through this Connection returns: the admin of the
    # Namespace sets it, an external server cannot (deployment-api-and-helpdesk-slice)
    data_class: Mapped[DataClass] = mapped_column(enum_column(DataClass, "data_class"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
