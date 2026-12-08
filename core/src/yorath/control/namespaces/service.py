"""Namespaces, membership and grants: the operations behind the API and ``yorath namespace``."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.deployments.service import recheck
from yorath.control.journal import AuditEventType, Journal
from yorath.control.model import (
    DEFAULT_NAMESPACE,
    GRANT_OPERATIONS,
    DataAsset,
    GrantKind,
    ModelProvider,
    ModelResource,
    Namespace,
    NamespaceMember,
    NamespaceRole,
    ResourceGrant,
    User,
)
from yorath.control.model.namespaces import NAME_PATTERN
from yorath.db import utcnow
from yorath.enforcement.namespaces import MANAGE, NotFound, ResourceKind, resolve
from yorath.enforcement.policy_store import load_policy_text, sync_default_policies


class NamespaceError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class InstallationScope:
    """The owner acting on installation resources (Model Resource): no Namespace of its own."""

    user: User

    @property
    def namespace_id(self) -> None:
        return None

    def audit_fields(self) -> dict[str, Any]:
        return {"actor_principal_id": self.user.id}


def _owner_only(actor: User) -> None:
    if actor.role != "owner":
        raise NamespaceError(403, "forbidden", "only the owner manages Namespaces")


async def by_name(session: AsyncSession, name: str) -> Namespace:
    ns = await session.scalar(select(Namespace).where(Namespace.name == name))
    if ns is None:
        raise NamespaceError(404, "namespace_not_found", f"Namespace {name} does not exist")
    return ns


async def create_namespace(
    session: AsyncSession, journal: Journal | None, name: str, *, actor: User, pdp: Any = None
) -> Namespace:
    """A new Namespace with the default policy set; only the owner creates one."""
    _owner_only(actor)
    if not NAME_PATTERN.match(name):
        raise NamespaceError(
            422, "invalid_name", "a Namespace name is a DNS label: a-z, 0-9 and -, up to 63"
        )
    if await session.scalar(select(Namespace).where(Namespace.name == name)):
        raise NamespaceError(409, "name_taken", f"Namespace {name} already exists")
    ns = Namespace(name=name, created_by=actor.id)
    session.add(ns)
    await session.flush()
    report = await sync_default_policies(session, ns.id)
    from yorath.control.deployments.builtin import ensure_model_api

    await ensure_model_api(session, ns)  # an API key issued here calls the models granted to it
    await session.commit()
    if pdp is not None:
        pdp.load(ns.id, await load_policy_text(session, ns.id) or "")
    if journal is not None:
        await journal.audit(
            AuditEventType.NAMESPACE_CREATED,
            namespace_id=ns.id,
            actor_principal_id=actor.id,
            details={"name": name, "policies": report.created},
        )
    return ns


async def set_enabled(
    session: AsyncSession, journal: Journal | None, name: str, enabled: bool, *, actor: User
) -> Namespace:
    _owner_only(actor)
    ns = await by_name(session, name)
    if name == DEFAULT_NAMESPACE and not enabled:
        raise NamespaceError(409, "default_namespace", "Namespace default cannot be disabled")
    ns.enabled = enabled
    await session.commit()
    if journal is not None:
        await journal.audit(
            AuditEventType.NAMESPACE_UPDATED,
            namespace_id=ns.id,
            actor_principal_id=actor.id,
            details={"name": name, "enabled": enabled},
        )
    return ns


@dataclass(frozen=True)
class NamespaceView:
    id: uuid.UUID
    name: str
    enabled: bool
    roles: list[str]
    created_at: datetime


async def visible_namespaces(session: AsyncSession, user: User) -> list[NamespaceView]:
    """The owner sees every Namespace; a member only the ones with a membership."""
    if user.role == "owner":
        rows = (await session.scalars(select(Namespace).order_by(Namespace.name))).all()
        every = sorted(r.value for r in NamespaceRole)
        return [NamespaceView(n.id, n.name, n.enabled, every, n.created_at) for n in rows]
    joined = (
        await session.execute(
            select(Namespace, NamespaceMember.roles)
            .join(NamespaceMember, NamespaceMember.namespace_id == Namespace.id)
            .where(NamespaceMember.user_id == user.id, Namespace.enabled.is_(True))
            .order_by(Namespace.name)
        )
    ).all()
    return [NamespaceView(n.id, n.name, n.enabled, sorted(r), n.created_at) for n, r in joined]


def _roles(roles: list[str]) -> list[str]:
    valid = {r.value for r in NamespaceRole}
    unknown = sorted(set(roles) - valid)
    if unknown:
        raise NamespaceError(422, "unknown_role", f"unknown roles: {', '.join(unknown)}")
    return sorted(set(roles))


async def set_member(
    session: AsyncSession,
    journal: Journal | None,
    ns: Namespace,
    login: str,
    roles: list[str],
    *,
    actor: User,
) -> NamespaceMember:
    """Adds the user or replaces their roles; the caller has checked ``admin`` of ``ns``."""
    clean = _roles(roles)
    user = await session.scalar(select(User).where(User.login == login))
    if user is None:
        raise NamespaceError(404, "user_not_found", f"user {login} does not exist")
    row = await session.get(NamespaceMember, (ns.id, user.id))
    if row is None:
        row = NamespaceMember(namespace_id=ns.id, user_id=user.id, roles=clean, added_by=actor.id)
        session.add(row)
    else:
        row.roles, row.added_by = clean, actor.id
    await session.commit()
    if journal is not None:
        await journal.audit(
            AuditEventType.NAMESPACE_MEMBER_ADDED,
            namespace_id=ns.id,
            actor_principal_id=actor.id,
            details={"user_id": str(user.id), "login": user.login, "roles": clean},
        )
    return row


async def remove_member(
    session: AsyncSession, journal: Journal | None, ns: Namespace, login: str, *, actor: User
) -> None:
    user = await session.scalar(select(User).where(User.login == login))
    row = await session.get(NamespaceMember, (ns.id, user.id)) if user else None
    if user is None or row is None:
        raise NamespaceError(404, "member_not_found", f"{login} is not a member of {ns.name}")
    await session.delete(row)
    await session.commit()
    if journal is not None:
        await journal.audit(
            AuditEventType.NAMESPACE_MEMBER_REMOVED,
            namespace_id=ns.id,
            actor_principal_id=actor.id,
            details={"user_id": str(user.id), "login": user.login},
        )


@dataclass(frozen=True)
class MemberView:
    user_id: uuid.UUID
    login: str
    display_name: str
    roles: list[str]


async def members(session: AsyncSession, ns: Namespace) -> list[MemberView]:
    rows = (
        await session.execute(
            select(User, NamespaceMember.roles)
            .join(NamespaceMember, NamespaceMember.user_id == User.principal_id)
            .where(NamespaceMember.namespace_id == ns.id)
            .order_by(User.login)
        )
    ).all()
    return [MemberView(u.id, u.login, u.display_name, sorted(r)) for u, r in rows]


async def add_default_member(session: AsyncSession, user: User, namespace_id: uuid.UUID) -> None:
    """A new ``member`` user may use the agents of the Namespace it was created in."""
    if user.role != "owner" and await session.get(NamespaceMember, (namespace_id, user.id)) is None:
        session.add(NamespaceMember(namespace_id=namespace_id, user_id=user.id, roles=[]))


# ---- grants --------------------------------------------------------------------------------


@dataclass(frozen=True)
class GrantView:
    id: uuid.UUID
    resource_kind: str
    resource_id: uuid.UUID
    resource_name: str
    from_namespace: str | None  # None for an installation resource
    to_namespace: str
    operations: list[str]
    granted_by: uuid.UUID | None
    created_at: datetime
    revoked_at: datetime | None


def _operations(kind: GrantKind, operations: list[str]) -> list[str]:
    allowed = GRANT_OPERATIONS[kind]
    bad = sorted(set(operations) - allowed)
    if not operations or bad:
        raise NamespaceError(
            422,
            "invalid_operations",
            f"{kind.value} grants carry {', '.join(sorted(allowed))}",
        )
    return sorted(set(operations))


async def grant(
    session: AsyncSession,
    journal: Journal | None,
    scope: Any,
    kind: GrantKind,
    resource_id: uuid.UUID,
    to_namespace: str,
    operations: list[str],
) -> ResourceGrant:
    """A Data Asset is granted by an ``admin`` of its Namespace (``scope``), a Model Resource by
    the owner. No copy is made; a grant does not widen any data class ceiling."""
    actor: User = scope.user
    ops = _operations(kind, operations)
    target = await by_name(session, to_namespace)
    if kind is GrantKind.DATA_ASSET:
        if not scope.has(NamespaceRole.ADMIN):
            raise NamespaceError(
                403, "forbidden", "only an admin of the source Namespace grants it"
            )
        try:
            await resolve(session, journal, scope, ResourceKind.DATA_ASSET, resource_id, MANAGE)
        except NotFound as exc:
            raise NamespaceError(404, "not_found", "source not found") from exc
        if target.id == scope.namespace_id:
            raise NamespaceError(409, "own_namespace", "the source already lives in this Namespace")
        from_ns: uuid.UUID | None = scope.namespace_id
    else:
        _owner_only(actor)
        try:
            await resolve(
                session, journal, InstallationScope(actor), ResourceKind.MODEL_RESOURCE,
                resource_id, MANAGE,
            )  # fmt: skip
        except NotFound as exc:
            raise NamespaceError(404, "not_found", "model not found") from exc
        from_ns = None
    live = await session.scalar(
        select(ResourceGrant).where(
            ResourceGrant.resource_kind == kind,
            ResourceGrant.resource_id == resource_id,
            ResourceGrant.to_namespace_id == target.id,
            ResourceGrant.revoked_at.is_(None),
        )
    )
    if live is not None:
        raise NamespaceError(409, "grant_exists", "revoke the live grant to change its operations")
    row = ResourceGrant(
        resource_kind=kind,
        resource_id=resource_id,
        to_namespace_id=target.id,
        operations=ops,
        granted_by=actor.id,
    )
    session.add(row)
    await session.commit()
    await recheck(session, target.id)  # a degraded Deployment may be complete again
    if journal is not None:
        details = {
            "resource_kind": kind.value,
            "resource_id": str(resource_id),
            "to_namespace": target.name,
            "operations": ops,
        }
        await journal.audit(
            AuditEventType.GRANT_CREATED,
            namespace_id=from_ns or target.id,
            actor_principal_id=actor.id,
            data_asset_id=resource_id if kind is GrantKind.DATA_ASSET else None,
            details=details,
        )
    return row


async def revoke(
    session: AsyncSession, journal: Journal | None, scope: Any, grant_id: uuid.UUID
) -> ResourceGrant:
    """Revoked by whoever may grant it; effective on the next call (nothing is cached)."""
    actor: User = scope.user
    row = await session.get(ResourceGrant, grant_id)
    if row is None or row.revoked_at is not None:
        raise NamespaceError(404, "grant_not_found", "no live grant with this id")
    if row.resource_kind == GrantKind.DATA_ASSET:
        asset = await session.get(DataAsset, row.resource_id)
        if asset is None or asset.namespace_id != scope.namespace_id:
            raise NamespaceError(404, "grant_not_found", "no live grant with this id")
        if not scope.has(NamespaceRole.ADMIN):
            raise NamespaceError(403, "forbidden", "only an admin of the source Namespace revokes")
        from_ns: uuid.UUID = asset.namespace_id
    else:
        _owner_only(actor)
        from_ns = row.to_namespace_id
    row.revoked_at, row.revoked_by = utcnow(), actor.id
    await session.commit()
    # a Deployment of the receiving Namespace bound to the resource is checked again
    await recheck(session, row.to_namespace_id)
    if journal is not None:
        await journal.audit(
            AuditEventType.GRANT_REVOKED,
            namespace_id=from_ns,
            actor_principal_id=actor.id,
            details={
                "grant_id": str(row.id),
                "resource_kind": row.resource_kind,
                "resource_id": str(row.resource_id),
            },
        )
    return row


async def grants_of(session: AsyncSession, namespace_id: uuid.UUID) -> list[GrantView]:
    """Grants the Namespace gave (its sources) and received (sources and models)."""
    own_assets = select(DataAsset.id).where(DataAsset.namespace_id == namespace_id)
    rows = (
        await session.scalars(
            select(ResourceGrant)
            .where(
                (ResourceGrant.to_namespace_id == namespace_id)
                | (
                    (ResourceGrant.resource_kind == GrantKind.DATA_ASSET)
                    & ResourceGrant.resource_id.in_(own_assets)
                )
            )
            .order_by(ResourceGrant.created_at.desc())
        )
    ).all()
    names = {n.id: n.name for n in (await session.scalars(select(Namespace))).all()}
    asset_ids = [r.resource_id for r in rows if r.resource_kind == GrantKind.DATA_ASSET]
    model_ids = [r.resource_id for r in rows if r.resource_kind == GrantKind.MODEL_RESOURCE]
    assets = {
        a.id: a
        for a in (await session.scalars(select(DataAsset).where(DataAsset.id.in_(asset_ids))))
    }
    models = {
        m.id: m.name
        for m in (
            await session.scalars(select(ModelResource).where(ModelResource.id.in_(model_ids)))
        )
    }
    out = []
    for r in rows:
        if r.resource_kind == GrantKind.DATA_ASSET:
            asset = assets.get(r.resource_id)
            name = asset.name if asset else "?"
            source = names.get(asset.namespace_id) if asset else None
        else:
            name, source = models.get(r.resource_id, "?"), None
        out.append(
            GrantView(
                r.id, str(r.resource_kind), r.resource_id, name, source,
                names.get(r.to_namespace_id, "?"), list(r.operations), r.granted_by,
                r.created_at, r.revoked_at,
            )
        )  # fmt: skip
    return out


@dataclass
class NamespaceModel:
    id: uuid.UUID
    name: str
    provider: str
    external: bool
    data_classes: list[str]
    context_length: int
    grant_id: uuid.UUID | None


async def models_of(
    session: AsyncSession, namespace_id: uuid.UUID, *, with_ungranted: bool
) -> list[NamespaceModel]:
    """Enabled models with the live grant to the Namespace; without ``with_ungranted`` only the
    granted ones: an ``admin`` does not learn what else the installation has."""
    granted = {
        g.resource_id: g.id
        for g in (
            await session.scalars(
                select(ResourceGrant).where(
                    ResourceGrant.to_namespace_id == namespace_id,
                    ResourceGrant.resource_kind == GrantKind.MODEL_RESOURCE,
                    ResourceGrant.revoked_at.is_(None),
                )
            )
        ).all()
    }
    rows = (
        await session.scalars(
            select(ModelResource)
            .where(ModelResource.enabled.is_(True))
            .order_by(ModelResource.name)
        )
    ).all()
    return [
        NamespaceModel(
            id=m.id,
            name=m.name,
            provider=m.provider.value,
            external=m.provider != ModelProvider.OLLAMA,
            data_classes=list(m.allowed_data_classes),
            context_length=m.context_length,
            grant_id=granted.get(m.id),
        )
        for m in rows
        if with_ungranted or m.id in granted
    ]


async def grant_model_to_default(session: AsyncSession, model: ModelResource) -> None:
    """A model registered on the installation is granted to ``default`` at once: the installation
    keeps working as before Namespaces; other Namespaces get it from the owner."""
    from yorath.control.model import DEFAULT_NAMESPACE_ID

    await session.flush()
    live = await session.scalar(
        select(ResourceGrant.id).where(
            ResourceGrant.resource_kind == GrantKind.MODEL_RESOURCE,
            ResourceGrant.resource_id == model.id,
            ResourceGrant.to_namespace_id == DEFAULT_NAMESPACE_ID,
            ResourceGrant.revoked_at.is_(None),
        )
    )
    if live is None:
        session.add(
            ResourceGrant(
                resource_kind=GrantKind.MODEL_RESOURCE,
                resource_id=model.id,
                to_namespace_id=DEFAULT_NAMESPACE_ID,
                operations=["invoke"],
            )
        )
