"""``/namespaces`` and ``/grants``: Namespaces for the owner, members and grants for ``admin``."""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from yorath.control.identity.deps import CurrentUser, Db, JournalDep
from yorath.control.model import GrantKind
from yorath.control.namespaces import service
from yorath.control.namespaces.scope import NsAdmin, require_role, scope_for
from yorath.control.namespaces.service import NamespaceError

router = APIRouter(tags=["namespaces"])


def _raise(exc: NamespaceError) -> None:
    raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from exc


class NamespaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=63)


class NamespacePatch(BaseModel):
    enabled: bool


class NamespaceOut(BaseModel):
    id: uuid.UUID
    name: str
    enabled: bool
    roles: list[str]
    created_at: datetime


class MemberIn(BaseModel):
    roles: list[str] = Field(default_factory=list, max_length=4)


class MemberOut(BaseModel):
    user_id: uuid.UUID
    login: str
    display_name: str
    roles: list[str]


class GrantIn(BaseModel):
    resource_kind: GrantKind
    resource_id: uuid.UUID
    to_namespace: str = Field(min_length=1, max_length=63)
    operations: list[str] = Field(min_length=1, max_length=3)


class GrantOut(BaseModel):
    id: uuid.UUID
    resource_kind: str
    resource_id: uuid.UUID
    resource_name: str
    from_namespace: str | None
    to_namespace: str
    operations: list[str]
    granted_by: uuid.UUID | None
    created_at: datetime
    revoked_at: datetime | None


@router.get("/namespaces", response_model=list[NamespaceOut])
async def list_namespaces(user: CurrentUser, db: Db):
    """The owner sees every Namespace; a member, the ones it belongs to, with its roles."""
    return [NamespaceOut(**v.__dict__) for v in await service.visible_namespaces(db, user)]


@router.post("/namespaces", response_model=NamespaceOut, status_code=201)
async def create_namespace(
    data: NamespaceIn, user: CurrentUser, db: Db, journal: JournalDep, request: Request
):
    try:
        ns = await service.create_namespace(
            db, journal, data.name, actor=user, pdp=request.app.state.pdp
        )
    except NamespaceError as exc:
        _raise(exc)
    views = {v.name: v for v in await service.visible_namespaces(db, user)}
    return NamespaceOut(**views[ns.name].__dict__)


@router.patch("/namespaces/{name}", response_model=NamespaceOut)
async def update_namespace(
    name: str, data: NamespacePatch, user: CurrentUser, db: Db, journal: JournalDep
):
    try:
        ns = await service.set_enabled(db, journal, name, data.enabled, actor=user)
    except NamespaceError as exc:
        _raise(exc)
    views = {v.name: v for v in await service.visible_namespaces(db, user)}
    return NamespaceOut(**views[ns.name].__dict__)


@router.get("/namespaces/{name}/members", response_model=list[MemberOut])
async def list_members(name: str, user: CurrentUser, db: Db):
    scope = await scope_for(db, user, name)
    require_role(scope, ["admin"])
    return [MemberOut(**m.__dict__) for m in await service.members(db, scope.namespace)]


@router.put("/namespaces/{name}/members/{login}", response_model=MemberOut)
async def set_member(
    name: str, login: str, data: MemberIn, user: CurrentUser, db: Db, journal: JournalDep
):
    """Adds the user to the Namespace or replaces their roles."""
    scope = await scope_for(db, user, name)
    require_role(scope, ["admin"])
    try:
        await service.set_member(db, journal, scope.namespace, login, data.roles, actor=user)
    except NamespaceError as exc:
        _raise(exc)
    found = {m.login: m for m in await service.members(db, scope.namespace)}
    return MemberOut(**found[login].__dict__)


@router.delete("/namespaces/{name}/members/{login}", status_code=204)
async def remove_member(name: str, login: str, user: CurrentUser, db: Db, journal: JournalDep):
    scope = await scope_for(db, user, name)
    require_role(scope, ["admin"])
    try:
        await service.remove_member(db, journal, scope.namespace, login, actor=user)
    except NamespaceError as exc:
        _raise(exc)


@router.get("/grants", response_model=list[GrantOut])
async def list_grants(scope: NsAdmin, db: Db):
    """Grants of the request Namespace: given (its sources) and received."""
    return [GrantOut(**g.__dict__) for g in await service.grants_of(db, scope.namespace_id)]


class NamespaceModelOut(BaseModel):
    id: uuid.UUID
    name: str
    provider: str
    external: bool
    data_classes: list[str]
    context_length: int
    grant_id: uuid.UUID | None  # the live grant to the request Namespace


@router.get("/grants/models", response_model=list[NamespaceModelOut])
async def list_namespace_models(scope: NsAdmin, db: Db):
    """Models as the request Namespace has them: the granted ones for its ``admin``; the owner
    also gets the models of the installation that are not granted yet, to grant them."""
    return [
        NamespaceModelOut(**vars(m))
        for m in await service.models_of(
            db, scope.namespace_id, with_ungranted=scope.user.role == "owner"
        )
    ]


@router.post("/grants", response_model=GrantOut, status_code=201)
async def create_grant(data: GrantIn, scope: NsAdmin, db: Db, journal: JournalDep):
    """A source of the request Namespace (its ``admin``) or a model of the installation (owner)."""
    try:
        row = await service.grant(
            db, journal, scope, data.resource_kind, data.resource_id, data.to_namespace,
            data.operations,
        )  # fmt: skip
    except NamespaceError as exc:
        _raise(exc)
    found = {g.id: g for g in await service.grants_of(db, scope.namespace_id)}
    if row.id not in found:  # a model granted to another Namespace than the request's
        found = {g.id: g for g in await service.grants_of(db, row.to_namespace_id)}
    return GrantOut(**found[row.id].__dict__)


@router.delete("/grants/{grant_id}", status_code=204)
async def revoke_grant(grant_id: uuid.UUID, scope: NsAdmin, db: Db, journal: JournalDep):
    try:
        await service.revoke(db, journal, scope, grant_id)
    except NamespaceError as exc:
        _raise(exc)
