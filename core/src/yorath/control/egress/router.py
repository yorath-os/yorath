"""``/egress``: the gateway of the request Namespace, for its ``admin`` (decision 51).

Resources are addressed by name inside the Namespace of the request, so a resource of another
Namespace answers like a missing one. A secret is written here and never read back; the Namespace
token is returned once, by the call that issues it.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from yorath.control.egress import gateway, service
from yorath.control.identity.deps import Db
from yorath.control.model import Access, AuthScheme, EgressMode, EgressProtocol, ResourceGroup
from yorath.control.namespaces.scope import NsAdmin

router = APIRouter(prefix="/egress", tags=["egress"])


class ResourceIn(BaseModel):
    # either a template of the catalog (and optionally another name), or the description itself
    template: str | None = None
    name: str | None = None
    kind: ResourceGroup | None = None
    protocol: EgressProtocol = EgressProtocol.HTTP
    hosts: list[str] = []
    upstream: str | None = None
    listen_port: int | None = None
    auth_scheme: AuthScheme = AuthScheme.NONE
    auth_header: str | None = None
    auth_prefix: str | None = None
    secret: str | None = None
    access: Access | None = None
    paths: list[str] = []


class ResourcePatch(BaseModel):
    kind: ResourceGroup | None = None
    hosts: list[str] | None = None
    upstream: str | None = None
    auth_scheme: AuthScheme | None = None
    auth_header: str | None = None
    auth_prefix: str | None = None
    secret: str | None = None  # a new secret; the old one is never shown
    access: Access | None = None
    paths: list[str] | None = None


class Enabled(BaseModel):
    enabled: bool


class ResourceOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: str
    protocol: str
    hosts: list[str]
    upstream: str | None
    listen_port: int | None
    auth_scheme: str
    auth_header: str | None
    auth_prefix: str | None
    secret_set: bool
    access: str
    paths: list[str]
    managed: bool
    enabled: bool
    template: str | None
    created_at: datetime


class TemplateOut(BaseModel):
    name: str
    title: str
    kind: str
    hosts: list[str]
    access: str = "read"


class ModeBody(BaseModel):
    mode: EgressMode


class ModeOut(BaseModel):
    mode: str
    token_set: bool
    open: bool  # mode learn: unknown addresses pass


class StatusOut(BaseModel):
    mode: str
    open: bool
    state: str
    token_set: bool
    ca_ready: bool
    network: str
    proxy: str
    reported_at: datetime | None


class TokenOut(BaseModel):
    token: str  # shown once


def _raise(exc: service.EgressError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})


def _out(resource) -> ResourceOut:
    return ResourceOut(**vars(service.view(resource)))


def _mode(namespace) -> ModeOut:
    return ModeOut(
        mode=namespace.egress_mode.value, token_set=namespace.egress_token_hash is not None,
        open=namespace.egress_mode is EgressMode.LEARN,
    )  # fmt: skip


@router.get("/templates", response_model=list[TemplateOut])
async def list_templates(scope: NsAdmin):
    return [
        TemplateOut(name=t.name, title=t.title, kind=t.kind.value, hosts=list(t.hosts))
        for t in service.templates()
    ]


@router.get("/resources", response_model=list[ResourceOut])
async def list_resources(scope: NsAdmin, db: Db):
    return [_out(r) for r in await service.in_namespace(db, scope.namespace_id)]


@router.post("/resources", response_model=ResourceOut, status_code=201)
async def create_resource(data: ResourceIn, scope: NsAdmin, db: Db, request: Request):
    secrets = request.app.state.secrets
    try:
        if data.template is not None:
            resource = await service.create_from_template(
                db, secrets, scope.namespace_id, scope.user.id, data.template, data.name
            )
        else:
            if data.name is None or data.kind is None or data.access is None:
                raise service.EgressError(422, "invalid", "name, kind and access are required")
            resource = await service.create(
                db, secrets, scope.namespace_id, scope.user.id, name=data.name, kind=data.kind,
                hosts=data.hosts, access=data.access, protocol=data.protocol,
                upstream=data.upstream, listen_port=data.listen_port,
                auth_scheme=data.auth_scheme, auth_header=data.auth_header,
                auth_prefix=data.auth_prefix, secret=data.secret, paths=data.paths,
            )  # fmt: skip
    except service.EgressError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return _out(resource)


async def _get(db: Db, scope, name: str):
    try:
        return await service.by_name(db, scope.namespace_id, name)
    except service.EgressError as exc:
        raise _raise(exc) from exc


@router.get("/resources/{name}", response_model=ResourceOut)
async def get_resource(name: str, scope: NsAdmin, db: Db):
    return _out(await _get(db, scope, name))


@router.patch("/resources/{name}", response_model=ResourceOut)
async def update_resource(name: str, data: ResourcePatch, scope: NsAdmin, db: Db, request: Request):
    resource = await _get(db, scope, name)
    try:
        await service.update(
            db, request.app.state.secrets, resource, scope.user.id, **data.model_dump()
        )
    except service.EgressError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return _out(resource)


@router.put("/resources/{name}/enabled", response_model=ResourceOut)
async def enable_resource(name: str, data: Enabled, scope: NsAdmin, db: Db):
    resource = await _get(db, scope, name)
    await service.set_enabled(db, resource, scope.user.id, data.enabled)
    await db.commit()
    return _out(resource)


@router.delete("/resources/{name}", status_code=204)
async def delete_resource(name: str, scope: NsAdmin, db: Db, request: Request):
    resource = await _get(db, scope, name)
    try:
        await service.delete(db, request.app.state.secrets, resource, scope.user.id)
    except service.EgressError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()


@router.get("/mode", response_model=ModeOut)
async def get_mode(scope: NsAdmin):
    return _mode(scope.namespace)


@router.put("/mode", response_model=ModeOut)
async def set_mode(data: ModeBody, scope: NsAdmin, db: Db, request: Request):
    state = request.app.state
    try:
        namespace = await service.set_mode(
            db, state.secrets, scope.namespace, scope.user.id, data.mode,
            state.settings.namespace_gateway_core_url,
        )  # fmt: skip
    except service.EgressError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return _mode(namespace)


@router.post("/token", response_model=TokenOut, status_code=201)
async def issue_token(scope: NsAdmin, db: Db, request: Request):
    try:
        token = await service.rotate_token(
            db, request.app.state.secrets, scope.namespace, scope.user.id
        )
    except service.EgressError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return TokenOut(token=token)


@router.get("/status", response_model=StatusOut)
async def get_status(scope: NsAdmin):
    return StatusOut(**vars(service.status(scope.namespace)))


@router.get("/ca", response_class=PlainTextResponse)
async def get_ca(scope: NsAdmin):
    """The public root certificate of the Namespace gateway, PEM. The key never leaves the node."""
    try:
        return PlainTextResponse(service.ca(scope.namespace), media_type="application/x-pem-file")
    except service.EgressError as exc:
        raise _raise(exc) from exc


# ---- resource requests and the summary -----------------------------------------------------------


class RequestOut(BaseModel):
    id: uuid.UUID
    host: str
    port: int
    protocol: str
    state: str
    hits: int
    first_seen: datetime
    last_seen: datetime
    resource: str | None
    template: str | None


class Approve(BaseModel):
    name: str
    access: Access
    kind: ResourceGroup = ResourceGroup.EXTERNAL_SERVICE
    upstream: str | None = None
    auth_scheme: AuthScheme = AuthScheme.NONE
    auth_header: str | None = None
    auth_prefix: str | None = None
    secret: str | None = None
    paths: list[str] = []


class FlowOut(BaseModel):
    resource: str | None
    host: str
    requests: int
    bytes: int
    last_at: datetime


@router.get("/requests", response_model=list[RequestOut])
async def list_requests(scope: NsAdmin, db: Db):
    return [RequestOut(**vars(r)) for r in await gateway.requests_of(db, scope.namespace_id)]


@router.post("/requests/{request_id}/approve", response_model=ResourceOut, status_code=201)
async def approve_request(
    request_id: uuid.UUID, data: Approve, scope: NsAdmin, db: Db, request: Request
):
    try:
        row = await gateway.request_by_id(db, scope.namespace_id, request_id)
        resource = await gateway.approve(
            db, request.app.state.secrets, row, scope.user.id, **data.model_dump()
        )
    except service.EgressError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return _out(resource)


@router.post("/requests/{request_id}/dismiss", status_code=204)
async def dismiss_request(request_id: uuid.UUID, scope: NsAdmin, db: Db):
    try:
        row = await gateway.request_by_id(db, scope.namespace_id, request_id)
        await gateway.dismiss(db, row, scope.user.id)
    except service.EgressError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()


class RefusalOut(BaseModel):
    at: datetime
    method: str | None
    path: str | None
    reason: str | None
    trace_id: str | None


@router.get("/requests/{request_id}/events", response_model=list[RefusalOut])
async def list_refusals(request_id: uuid.UUID, scope: NsAdmin, db: Db):
    """The last refusals of the address of a resource request: what the runtime asked for."""
    try:
        row = await gateway.request_by_id(db, scope.namespace_id, request_id)
    except service.EgressError as exc:
        raise _raise(exc) from exc
    return [RefusalOut(**vars(r)) for r in await gateway.refusals_of(db, row)]


@router.get("/flows", response_model=list[FlowOut])
async def list_flows(scope: NsAdmin, db: Db, hours: Annotated[int, Query(ge=1, le=24 * 30)] = 24):
    """Allowed reads of the runtime of this Namespace: resource → address, by the hour."""
    return [FlowOut(**vars(f)) for f in await gateway.flows_of(db, scope.namespace_id, hours)]
