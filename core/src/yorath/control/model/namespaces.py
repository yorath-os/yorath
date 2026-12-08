"""Namespace: the isolation boundary of resources (decision 47), modeled on Kubernetes.

A Namespace resource (Data Asset, Deployment, Execution, Policy, API key, journal records) carries a
mandatory ``namespace_id``; an installation resource (Model Resource) carries none and reaches a
Namespace only through a grant. Membership is a RoleBinding: one row per user and Namespace with
any combination of roles; an empty set means a plain member who may use the Namespace agents.
"""

import re
import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from yorath.control.model.egress import EgressMode
from yorath.db import Base, CreatedAt, UUIDPk, enum_column

DEFAULT_NAMESPACE = "default"
# ``default`` exists on every installation from migration 0008 on, with this fixed id: installation
# events without an Execution (logins, nodes) and the built-in agents belong to it
DEFAULT_NAMESPACE_ID = uuid.UUID("019ac000-0000-7000-8000-000000000001")
# a Kubernetes Namespace name: an RFC 1123 DNS label
NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")


class NamespaceRole(StrEnum):
    ADMIN = "admin"  # sources, Deployments, grants, membership, the journal of the Namespace
    EDITOR = "editor"  # documents of the Namespace sources
    APPROVER = "approver"  # accepted and stored; no behavior yet
    OPERATOR = "operator"  # accepted and stored; no behavior yet


class GrantKind(StrEnum):
    DATA_ASSET = "data_asset"
    MODEL_RESOURCE = "model_resource"


# operations a grant may carry, per resource kind
GRANT_OPERATIONS: dict[GrantKind, frozenset[str]] = {
    GrantKind.DATA_ASSET: frozenset({"search", "read", "query"}),
    GrantKind.MODEL_RESOURCE: frozenset({"invoke"}),
}


class Namespace(UUIDPk, CreatedAt, Base):
    __tablename__ = "namespaces"

    name: Mapped[str] = mapped_column(String(63), unique=True)
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
    # the egress gateway of the Namespace (decision 51, ``model/egress.py``): ``off | enforce |
    # learn``. The Namespace token and the gateway key are in the secret store; here are their
    # sha256, to recognize a presented value without decrypting
    egress_mode: Mapped[EgressMode] = mapped_column(
        enum_column(EgressMode, "egress_mode"), default=EgressMode.OFF, server_default="off"
    )
    egress_token_hash: Mapped[str | None] = mapped_column(String(64))
    egress_key_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    # what the node agent reports of the gateway container: the public root certificate and state
    egress_ca: Mapped[str | None] = mapped_column(Text)
    egress_state: Mapped[str | None] = mapped_column(String(32))
    egress_reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NamespaceMember(CreatedAt, Base):
    __tablename__ = "namespace_members"

    namespace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("namespaces.id"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.principal_id"), primary_key=True)
    roles: Mapped[list[str]] = mapped_column(ARRAY(String(32)), default=list, server_default="{}")
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))


class ResourceGrant(UUIDPk, CreatedAt, Base):
    """A resource given to another Namespace for some operations; no copy is made."""

    __tablename__ = "resource_grants"
    __table_args__ = (
        Index("ix_resource_grants_target", "to_namespace_id", "resource_kind", "resource_id"),
        # one live grant per resource and Namespace: a change of operations is revoke + grant
        Index(
            "uq_resource_grants_live",
            "resource_kind",
            "resource_id",
            "to_namespace_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    resource_kind: Mapped[GrantKind] = mapped_column(String(32))
    resource_id: Mapped[uuid.UUID]
    to_namespace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("namespaces.id"))
    operations: Mapped[list[str]] = mapped_column(ARRAY(String(32)))
    granted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
