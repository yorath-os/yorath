"""``/connections``: the Connections of the request Namespace, for its ``admin``.

A Connection of another Namespace answers like a missing one (``resolve``). The secret is written
here and never read back: the view has only ``secret_set``.
"""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from yorath.control.connections import service
from yorath.control.identity.deps import Db, JournalDep
from yorath.control.model import Connection, DataClass
from yorath.control.namespaces.scope import NsAdmin, RequestScope
from yorath.enforcement.namespaces import MANAGE, NotFound, ResourceKind, resolve

router = APIRouter(prefix="/connections", tags=["connections"])


class ConnectionIn(BaseModel):
    name: str
    provider: str
    config: dict[str, Any] = {}
    secret: str | None = None
    allowed_operations: list[str] = []
    # the class of what its operations return: the admin decides, the server cannot
    data_class: DataClass


class ConnectionPatch(BaseModel):
    config: dict[str, Any] | None = None
    secret: str | None = None  # a new secret; the old one is never shown
    allowed_operations: list[str] | None = None
    data_class: DataClass | None = None


class Enabled(BaseModel):
    enabled: bool


class ConnectionOut(BaseModel):
    id: uuid.UUID
    name: str
    namespace: str
    provider: str
    config: dict[str, Any]
    secret_set: bool
    allowed_operations: list[str]
    enabled: bool
    data_class: str
    created_at: datetime


def _raise(exc: service.ConnectionSetupError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})


async def _get(
    db: Db, journal: JournalDep, scope: RequestScope, connection_id: uuid.UUID
) -> Connection:
    try:
        return await resolve(db, journal, scope, ResourceKind.CONNECTION, connection_id, MANAGE)
    except NotFound as exc:
        raise HTTPException(404, detail="connection_not_found") from exc


async def _out(db: Db, connection: Connection) -> ConnectionOut:
    return ConnectionOut(**vars(await service.view(db, connection)))


@router.get("", response_model=list[ConnectionOut])
async def list_connections(scope: NsAdmin, db: Db):
    return [await _out(db, c) for c in await service.in_namespace(db, scope.namespace_id)]


@router.post("", response_model=ConnectionOut, status_code=201)
async def create_connection(data: ConnectionIn, scope: NsAdmin, db: Db, request: Request):
    try:
        connection = await service.create(
            db, request.app.state.secrets, scope.namespace_id, scope.user.id,
            name=data.name, provider=data.provider, config=data.config, secret=data.secret,
            allowed_operations=data.allowed_operations, data_class=data.data_class,
        )  # fmt: skip
    except service.ConnectionSetupError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return await _out(db, connection)


@router.get("/{connection_id}", response_model=ConnectionOut)
async def get_connection(connection_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db):
    return await _out(db, await _get(db, journal, scope, connection_id))


@router.patch("/{connection_id}", response_model=ConnectionOut)
async def update_connection(
    connection_id: uuid.UUID, data: ConnectionPatch, journal: JournalDep, scope: NsAdmin, db: Db,
    request: Request,
):  # fmt: skip
    connection = await _get(db, journal, scope, connection_id)
    try:
        await service.update(
            db, request.app.state.secrets, connection, scope.user.id, config=data.config,
            secret=data.secret, allowed_operations=data.allowed_operations,
            data_class=data.data_class,
        )  # fmt: skip
    except service.ConnectionSetupError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    return await _out(db, connection)


@router.put("/{connection_id}/enabled", response_model=ConnectionOut)
async def enable_connection(
    connection_id: uuid.UUID, data: Enabled, journal: JournalDep, scope: NsAdmin, db: Db
):
    connection = await _get(db, journal, scope, connection_id)
    await service.set_enabled(db, connection, scope.user.id, data.enabled)
    return await _out(db, connection)
