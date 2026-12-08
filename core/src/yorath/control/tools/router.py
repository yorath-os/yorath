"""``/tools``: the tool catalog. The owner registers, refreshes, confirms and disables; an admin of
a Namespace reads the built-in operations and the confirmed ones of external providers.

The catalog is an installation resource: reading it by id goes through ``resolve`` like any other
resource, and every change answers 403 to anyone but the owner. Registering a provider gives no
Deployment anything: a run gets an operation only through a slot binding of its Deployment.
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.identity.deps import Db, JournalDep
from yorath.control.model import Effect, Operation, OperationState, ProviderKind, ToolProvider
from yorath.control.namespaces.scope import NsAdmin, RequestScope
from yorath.control.tools import catalog
from yorath.control.tools.contract import suggested_effect
from yorath.enforcement.namespaces import NotFound, ResourceKind, resolve

router = APIRouter(prefix="/tools", tags=["tools"])
READ = "read"


class OperationOut(BaseModel):
    id: uuid.UUID
    ref: str  # <provider>.<name>
    provider: str
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    effect: Effect
    suggested_effect: Effect  # from the server's annotations: a hint of an untrusted server
    contract_version: str
    confirmed_version: str | None
    state: OperationState
    enabled: bool
    offered: bool  # False: the core uses it itself, the model gets no tool
    requires_connection: bool
    callable: bool  # enabled, confirmed, its provider enabled


class ProviderOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: ProviderKind
    url: str | None
    server_name: str | None
    server_version: str | None
    requires_connection: bool
    config_schema: dict[str, Any] | None
    enabled: bool
    refreshed_at: datetime | None
    refresh_error: str | None
    operations: list[OperationOut]


class ProviderIn(BaseModel):
    name: str
    url: str
    requires_connection: bool = False
    config_schema: dict[str, Any] | None = None


class ConfirmIn(BaseModel):
    effect: Effect


class RefreshOut(BaseModel):
    added: list[str]
    updated: list[str]
    changed: list[str]
    removed: list[str]
    provider: ProviderOut


class Enabled(BaseModel):
    enabled: bool = Field(description="false stops the next call in every Namespace")


def _raise(exc: catalog.CatalogError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})


def _owner(scope: RequestScope) -> None:
    if not scope.is_owner:
        raise HTTPException(403, detail="forbidden")


def visible(provider: ToolProvider, op: Operation, owner: bool) -> bool:
    """An admin of a Namespace sees built-in operations and the ones the owner confirmed."""
    return owner or provider.kind is ProviderKind.BUILTIN or op.confirmed_version is not None


def operation_out(provider: ToolProvider, op: Operation) -> OperationOut:
    return OperationOut(
        id=op.id, ref=catalog.ref(provider, op), provider=provider.name, name=op.name,
        description=op.description, input_schema=op.input_schema, output_schema=op.output_schema,
        effect=op.effect, suggested_effect=Effect(suggested_effect(op.annotations)),
        contract_version=op.contract_version, confirmed_version=op.confirmed_version,
        state=op.state, enabled=op.enabled, offered=op.offered,
        requires_connection=provider.requires_connection,
        callable=provider.enabled and op.enabled and op.state is OperationState.CONFIRMED,
    )  # fmt: skip


async def provider_out(db: AsyncSession, provider: ToolProvider, owner: bool) -> ProviderOut:
    ops = (
        await db.scalars(
            select(Operation)
            .where(Operation.provider_id == provider.id)
            .order_by(Operation.created_at, Operation.name)
        )
    ).all()
    return ProviderOut(
        id=provider.id, name=provider.name, kind=provider.kind, url=provider.url,
        server_name=provider.server_name, server_version=provider.server_version,
        requires_connection=provider.requires_connection, config_schema=provider.config_schema,
        enabled=provider.enabled, refreshed_at=provider.refreshed_at,
        refresh_error=provider.refresh_error if owner else None,
        operations=[operation_out(provider, o) for o in ops if visible(provider, o, owner)],
    )  # fmt: skip


async def _provider(
    db: AsyncSession, journal: JournalDep, scope: RequestScope, provider_id: uuid.UUID
) -> ToolProvider:
    try:
        return await resolve(db, journal, scope, ResourceKind.TOOL_PROVIDER, provider_id, READ)
    except NotFound as exc:
        raise HTTPException(404, detail="provider_not_found") from exc


async def _operation(
    db: AsyncSession, journal: JournalDep, scope: RequestScope, operation_id: uuid.UUID
) -> Operation:
    try:
        return await resolve(db, journal, scope, ResourceKind.OPERATION, operation_id, READ)
    except NotFound as exc:
        raise HTTPException(404, detail="operation_not_found") from exc


@router.get("", response_model=list[ProviderOut])
async def list_catalog(scope: NsAdmin, db: Db):
    providers = (await db.scalars(select(ToolProvider).order_by(ToolProvider.created_at))).all()
    out = [await provider_out(db, p, scope.is_owner) for p in providers]
    # an admin does not see a provider with nothing confirmed yet
    return [p for p in out if scope.is_owner or p.kind is ProviderKind.BUILTIN or p.operations]


@router.post("/providers", response_model=ProviderOut, status_code=201)
async def register_provider(data: ProviderIn, scope: NsAdmin, db: Db, request: Request):
    """Reads ``tools/list`` of the server; every operation waits for the owner's confirmation."""
    _owner(scope)
    try:
        provider = await catalog.register(
            db, request.app.state.mcp_http, scope.user.id, data.name, data.url,
            requires_connection=data.requires_connection, config_schema=data.config_schema,
        )  # fmt: skip
    except catalog.CatalogError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return await provider_out(db, provider, True)


@router.get("/providers/{provider_id}", response_model=ProviderOut)
async def get_provider(provider_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db):
    provider = await _provider(db, journal, scope, provider_id)
    out = await provider_out(db, provider, scope.is_owner)
    if not scope.is_owner and provider.kind is not ProviderKind.BUILTIN and not out.operations:
        raise HTTPException(404, detail="provider_not_found")
    return out


@router.post("/providers/{provider_id}/refresh", response_model=RefreshOut)
async def refresh_provider(
    provider_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db, request: Request
):
    _owner(scope)
    provider = await _provider(db, journal, scope, provider_id)
    try:
        result = await catalog.refresh(db, request.app.state.mcp_http, provider, scope.user.id)
    except catalog.CatalogError as exc:
        raise _raise(exc) from exc
    return RefreshOut(
        added=result.added, updated=result.updated, changed=result.changed,
        removed=result.removed, provider=await provider_out(db, provider, True),
    )  # fmt: skip


@router.put("/providers/{provider_id}/enabled", response_model=ProviderOut)
async def enable_provider(
    provider_id: uuid.UUID, data: Enabled, journal: JournalDep, scope: NsAdmin, db: Db
):
    _owner(scope)
    provider = await _provider(db, journal, scope, provider_id)
    await catalog.set_provider_enabled(db, provider, scope.user.id, data.enabled)
    return await provider_out(db, provider, True)


@router.delete("/providers/{provider_id}", status_code=204)
async def remove_provider(provider_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db):
    _owner(scope)
    provider = await _provider(db, journal, scope, provider_id)
    try:
        await catalog.remove(db, provider, scope.user.id)
    except catalog.CatalogError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    return Response(status_code=204)


async def _op_out(db: AsyncSession, op: Operation) -> OperationOut:
    provider = await db.get(ToolProvider, op.provider_id)
    assert provider is not None
    return operation_out(provider, op)


@router.post("/operations/{operation_id}/confirm", response_model=OperationOut)
async def confirm_operation(
    operation_id: uuid.UUID, data: ConfirmIn, journal: JournalDep, scope: NsAdmin, db: Db
):
    """Accepts the description, the schemas and the kind of effect as the catalog shows them."""
    _owner(scope)
    op = await _operation(db, journal, scope, operation_id)
    try:
        await catalog.confirm(db, op, scope.user.id, data.effect)
    except catalog.CatalogError as exc:
        raise _raise(exc) from exc
    return await _op_out(db, op)


@router.put("/operations/{operation_id}/enabled", response_model=OperationOut)
async def enable_operation(
    operation_id: uuid.UUID, data: Enabled, journal: JournalDep, scope: NsAdmin, db: Db
):
    _owner(scope)
    op = await _operation(db, journal, scope, operation_id)
    await catalog.set_operation_enabled(db, op, scope.user.id, data.enabled)
    return await _op_out(db, op)
