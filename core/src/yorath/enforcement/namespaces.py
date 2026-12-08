"""Namespace check of a resource (decision 47): the one door to a resource by its id.

``resolve`` gives the resource only when it lives in the Namespace of the caller or a live grant
gives that Namespace the operation; otherwise ``NotFound``, the same answer as for an id that does
not exist. The true reason goes to the audit as ``namespace.denied``. The check runs before the PDP
and before any content is read: the PDP never sees an entity of a foreign resource.

``bound_assets`` is the same rule for the sources a Deployment bound to a slot: each one goes
through ``resolve`` on every call, so a revoked grant closes the source at once.
"""

import uuid
from enum import StrEnum
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.journal import AuditEventType, Journal
from yorath.control.journal import Decision as AuditDecision
from yorath.control.model import (
    AssetKind,
    Connection,
    DataAsset,
    Deployment,
    Document,
    Execution,
    GrantKind,
    ModelResource,
    NamespaceMember,
    NamespaceRole,
    Operation,
    ResourceGrant,
    ToolProvider,
    User,
)

ALL_ROLES = frozenset(r.value for r in NamespaceRole)


async def namespace_roles(
    session: AsyncSession, user: User, namespace_id: uuid.UUID
) -> frozenset[str] | None:
    """The user's roles in the Namespace; ``None`` without membership. The owner has them all."""
    if user.role == "owner":
        return ALL_ROLES
    row = await session.get(NamespaceMember, (namespace_id, user.id))
    return frozenset(row.roles) if row is not None else None


class ResourceKind(StrEnum):
    DATA_ASSET = "data_asset"
    DOCUMENT = "document"  # a document lives in the Namespace of its source
    MODEL_RESOURCE = "model_resource"
    EXECUTION = "execution"
    DEPLOYMENT = "deployment"  # managed only by its own Namespace: no grant opens it
    CONNECTION = "connection"  # a mailbox or queue of a provider: no grant opens it either
    # the tool catalog: installation resources of the owner that every Namespace may read (its
    # admins see the catalog); what a run may call comes from its bindings, never from here
    TOOL_PROVIDER = "tool_provider"
    OPERATION = "operation"


CATALOG = (ResourceKind.TOOL_PROVIDER, ResourceKind.OPERATION)


# an operation no grant carries: the resource must be the caller's own
MANAGE = "manage"


class DenyReason(StrEnum):
    FOREIGN_NAMESPACE = "foreign_namespace"
    GRANT_MISSING = "grant_missing"
    GRANT_REVOKED = "grant_revoked"


class NotFound(Exception):
    """Not in this Namespace: indistinguishable from an id that does not exist."""

    code = "not_found"

    def __init__(self, kind: ResourceKind) -> None:
        super().__init__(f"{kind.value} not found")
        self.kind = kind


class Scope(Protocol):
    """Who asks: an Execution context or a request of a signed-in user.

    ``namespace_id`` is ``None`` only for the owner's installation-wide view of the journal.
    """

    @property
    def namespace_id(self) -> uuid.UUID | None: ...

    def audit_fields(self) -> dict[str, Any]: ...


_GRANT_KIND = {
    ResourceKind.DATA_ASSET: GrantKind.DATA_ASSET,
    ResourceKind.DOCUMENT: GrantKind.DATA_ASSET,
    ResourceKind.MODEL_RESOURCE: GrantKind.MODEL_RESOURCE,
}


async def _load(
    session: AsyncSession, kind: ResourceKind, resource_id: uuid.UUID
) -> tuple[Any, uuid.UUID | None, uuid.UUID] | None:
    """The row, its Namespace and the id a grant would name (a document: its source)."""
    if kind is ResourceKind.DATA_ASSET:
        asset = await session.get(DataAsset, resource_id)
        return (asset, asset.namespace_id, asset.id) if asset else None
    if kind is ResourceKind.DOCUMENT:
        doc = await session.get(Document, resource_id)
        if doc is None:
            return None
        source = await session.get(DataAsset, doc.asset_id)
        assert source is not None  # documents.asset_id is a foreign key
        return doc, source.namespace_id, source.id
    if kind is ResourceKind.MODEL_RESOURCE:
        model = await session.get(ModelResource, resource_id)
        return (model, model.namespace_id, model.id) if model else None
    if kind is ResourceKind.CONNECTION:
        connection = await session.get(Connection, resource_id)
        return (connection, connection.namespace_id, connection.id) if connection else None
    if kind is ResourceKind.TOOL_PROVIDER:
        provider = await session.get(ToolProvider, resource_id)
        return (provider, None, provider.id) if provider else None
    if kind is ResourceKind.OPERATION:
        operation = await session.get(Operation, resource_id)
        return (operation, None, operation.id) if operation else None
    if kind is ResourceKind.DEPLOYMENT:
        deployment = await session.get(Deployment, resource_id)
        return (deployment, deployment.namespace_id, deployment.id) if deployment else None
    execution = await session.get(Execution, resource_id)
    return (execution, execution.namespace_id, execution.id) if execution else None


async def grant_reason(
    session: AsyncSession,
    kind: GrantKind,
    resource_id: uuid.UUID,
    namespace_id: uuid.UUID,
    operation: str,
    *,
    installation: bool = False,
) -> DenyReason | None:
    """``None`` when a live grant gives the Namespace the operation, else why not."""
    grants = (
        await session.scalars(
            select(ResourceGrant)
            .where(
                ResourceGrant.resource_kind == kind,
                ResourceGrant.resource_id == resource_id,
                ResourceGrant.to_namespace_id == namespace_id,
            )
            .order_by(ResourceGrant.created_at.desc())
        )
    ).all()
    live = [g for g in grants if g.revoked_at is None]
    if live:
        return None if operation in live[0].operations else DenyReason.GRANT_MISSING
    if grants:
        return DenyReason.GRANT_REVOKED
    return DenyReason.GRANT_MISSING if installation else DenyReason.FOREIGN_NAMESPACE


async def audit_denied(
    journal: Journal | None,
    scope: Scope,
    kind: ResourceKind,
    resource_id: uuid.UUID,
    operation: str,
    reason: DenyReason,
) -> None:
    """For the admin of the caller's Namespace and the owner: kind and reason, never the name."""
    if journal is None:
        return
    await journal.audit(
        AuditEventType.NAMESPACE_DENIED,
        **scope.audit_fields(),
        decision=AuditDecision.DENY,
        reason=reason.value,
        details={
            "resource_kind": kind.value,
            "resource_id": str(resource_id),
            "operation": operation,
        },
    )


async def resolve(
    session: AsyncSession,
    journal: Journal | None,
    scope: Scope,
    kind: ResourceKind,
    resource_id: uuid.UUID,
    operation: str,
) -> Any:
    """The resource, or ``NotFound`` for a missing and for a foreign one alike."""
    loaded = await _load(session, kind, resource_id)
    if loaded is None:
        raise NotFound(kind)
    row, owner_ns, grant_id = loaded
    if scope.namespace_id is None or owner_ns == scope.namespace_id:
        return row
    if kind in CATALOG and operation != MANAGE:
        return row  # the catalog is read by every Namespace; managing it is the owner's
    grant_kind = _GRANT_KIND.get(kind)
    reason = (
        DenyReason.FOREIGN_NAMESPACE
        if grant_kind is None or operation == MANAGE
        else await grant_reason(
            session, grant_kind, grant_id, scope.namespace_id, operation,
            installation=owner_ns is None,
        )
    )  # fmt: skip
    if reason is None:
        return row
    await audit_denied(journal, scope, kind, resource_id, operation, reason)
    raise NotFound(kind)


async def bound_assets(
    session: AsyncSession,
    journal: Journal | None,
    scope: Scope,
    asset_ids: tuple[uuid.UUID, ...] | list[uuid.UUID],
    kind: AssetKind,
    operation: str,
) -> list[DataAsset]:
    """The enabled sources of the kind among the ones bound to a slot that the Namespace may use
    for the operation now: own ones and the ones a live grant opens. Any other one gives
    ``namespace.denied`` with its reason and drops out."""
    out: list[DataAsset] = []
    for asset_id in asset_ids:
        try:
            asset: DataAsset = await resolve(
                session, journal, scope, ResourceKind.DATA_ASSET, asset_id, operation
            )
        except NotFound:
            continue
        if asset.kind is kind and asset.enabled:
            out.append(asset)
    return out


async def granted_model_ids(session: AsyncSession, namespace_id: uuid.UUID) -> set[uuid.UUID]:
    """Model Resources the Namespace may ``invoke``: for a listing such as the chat model menu."""
    rows = await session.scalars(
        select(ResourceGrant.resource_id).where(
            ResourceGrant.resource_kind == GrantKind.MODEL_RESOURCE,
            ResourceGrant.to_namespace_id == namespace_id,
            ResourceGrant.revoked_at.is_(None),
            ResourceGrant.operations.contains(["invoke"]),
        )
    )
    return set(rows.all())
