"""``/deployments``: the Deployments of the request Namespace, for its ``admin``.

A Deployment of another Namespace answers like a missing one (``resolve``). Bindings name a
source of the Namespace by its name or a granted one by its id, a model, an agent or a tool by name.
"""

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from yorath.control.agents.model_choice import ModelChoiceError, check_window
from yorath.control.agents.schemas import DeploymentOut
from yorath.control.agents.service import deployment_out
from yorath.control.deployments import keys, service
from yorath.control.identity.deps import Db, JournalDep
from yorath.control.model import (
    Agent,
    AgentRevision,
    DataClass,
    Deployment,
    DeploymentKey,
    RevisionPolicy,
)
from yorath.control.namespaces.scope import NsAdmin, RequestScope
from yorath.enforcement.namespaces import MANAGE, NotFound, ResourceKind, resolve

router = APIRouter(prefix="/deployments", tags=["deployments"])


class DeploymentCreate(BaseModel):
    agent: str
    bindings: dict[str, list[str]] = {}
    revision_policy: RevisionPolicy = RevisionPolicy.LATEST


class BindingsIn(BaseModel):
    bindings: dict[str, list[str]]


class DeploymentPatch(BaseModel):
    revision_policy: RevisionPolicy
    revision_no: int | None = None  # with pinned: the revision to stay on


class CheckOut(BaseModel):
    problems: list[dict[str, str]]


def _raise(exc: service.DeploymentError | ModelChoiceError) -> HTTPException:
    detail: dict = {"code": exc.code, "message": str(exc)}
    if isinstance(exc, service.DeploymentError) and exc.problems is not None:
        detail["problems"] = exc.problems
    return HTTPException(exc.status, detail=detail)


async def _get(
    db: Db, journal: JournalDep, scope: RequestScope, deployment_id: uuid.UUID
) -> Deployment:
    try:
        return await resolve(db, journal, scope, ResourceKind.DEPLOYMENT, deployment_id, MANAGE)
    except NotFound as exc:
        raise HTTPException(404, detail="deployment_not_found") from exc


async def _model_fits(db: Db, request: Request, deployment: Deployment, bindings: dict) -> None:
    """A connected agent needs its context window: the default model of the binding is checked."""
    agent = await db.get(Agent, deployment.agent_id)
    first = next(iter(bindings.get("model") or []), None)
    if agent is not None and first:
        await check_window(db, request.app.state.manifest, agent.name, first)


@router.get("", response_model=list[DeploymentOut])
async def list_deployments(scope: NsAdmin, db: Db):
    from sqlalchemy import select

    rows = (
        await db.scalars(
            select(Deployment)
            .where(Deployment.namespace_id == scope.namespace_id)
            .order_by(Deployment.created_at)
        )
    ).all()
    return [await deployment_out(db, d) for d in rows]


@router.post("", response_model=DeploymentOut, status_code=201)
async def create_deployment(data: DeploymentCreate, scope: NsAdmin, db: Db):
    """A ``draft``: activation is a separate step that runs the check."""
    try:
        deployment = await service.create(
            db, scope.namespace_id, scope.user.id, data.agent, data.bindings,
            revision_policy=data.revision_policy,
        )  # fmt: skip
    except service.DeploymentError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return await deployment_out(db, deployment)


@router.get("/{deployment_id}", response_model=DeploymentOut)
async def get_deployment(deployment_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db):
    return await deployment_out(db, await _get(db, journal, scope, deployment_id))


@router.put("/{deployment_id}/bindings", response_model=DeploymentOut)
async def set_bindings(
    deployment_id: uuid.UUID,
    journal: JournalDep,
    data: BindingsIn,
    scope: NsAdmin,
    db: Db,
    request: Request,
):
    """Replaces the bindings of the named slots; an active Deployment is checked again."""
    deployment = await _get(db, journal, scope, deployment_id)
    try:
        await _model_fits(db, request, deployment, data.bindings)
        await service.set_bindings(db, deployment, scope.user.id, data.bindings)
    except (service.DeploymentError, ModelChoiceError) as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return await deployment_out(db, deployment)


@router.patch("/{deployment_id}", response_model=DeploymentOut)
async def update_deployment(
    deployment_id: uuid.UUID, journal: JournalDep, data: DeploymentPatch, scope: NsAdmin, db: Db
):
    deployment = await _get(db, journal, scope, deployment_id)
    try:
        await service.set_revision_policy(
            db, deployment, scope.user.id, data.revision_policy, data.revision_no
        )
    except service.DeploymentError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return await deployment_out(db, deployment)


@router.post("/{deployment_id}/check", response_model=CheckOut)
async def check_deployment(deployment_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db):
    """The activation check without changing the status."""
    deployment = await _get(db, journal, scope, deployment_id)
    revision = await db.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    problems = await service.check(db, deployment, service.card_of(revision), revision.revision_no)
    return CheckOut(problems=[p.as_dict() for p in problems])


@router.post("/{deployment_id}/activate", response_model=DeploymentOut)
async def activate_deployment(
    deployment_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db
):
    """422 with the problems when the check is not empty; the status stays as it was."""
    deployment = await _get(db, journal, scope, deployment_id)
    try:
        await service.activate(db, deployment, scope.user.id)
    except service.DeploymentError as exc:
        await db.commit()  # the problems found are kept on the Deployment
        raise _raise(exc) from exc
    await db.commit()
    await service.recheck(db, scope.namespace_id)  # a caller waiting for it as a recipient
    return await deployment_out(db, deployment)


@router.post("/{deployment_id}/disable", response_model=DeploymentOut)
async def disable_deployment(deployment_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db):
    deployment = await _get(db, journal, scope, deployment_id)
    await service.disable(db, deployment, scope.user.id)
    await db.commit()
    return await deployment_out(db, deployment)


# ---- external runtime: class ceiling and Deployment keys (decision 50) ----------------------


class ExternalClassIn(BaseModel):
    data_class: DataClass


class KeyIn(BaseModel):
    expires_at: datetime | None = None


class KeyOut(BaseModel):
    id: uuid.UUID
    prefix: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    last_used_from: str | None
    live: bool


class KeyCreated(KeyOut):
    key: str  # the only time the value leaves the core


def _key_out(key: DeploymentKey) -> dict:
    return {
        "id": key.id, "prefix": key.prefix, "created_at": key.created_at,
        "expires_at": key.expires_at, "revoked_at": key.revoked_at,
        "last_used_at": key.last_used_at, "last_used_from": key.last_used_from,
        "live": keys.is_live(key),
    }  # fmt: skip


@router.put("/{deployment_id}/external-class", response_model=DeploymentOut)
async def set_external_class(
    deployment_id: uuid.UUID, journal: JournalDep, data: ExternalClassIn, scope: NsAdmin, db: Db
):
    """The highest class the external runtime of the Deployment may receive."""
    deployment = await _get(db, journal, scope, deployment_id)
    try:
        await service.set_external_class(db, deployment, scope.user.id, data.data_class)
    except service.DeploymentError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return await deployment_out(db, deployment)


@router.get("/{deployment_id}/keys", response_model=list[KeyOut])
async def list_keys(deployment_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db):
    """Prefix, expiry and the last call with its address: never a value."""
    deployment = await _get(db, journal, scope, deployment_id)
    return [_key_out(k) for k in await keys.keys_of(db, deployment)]


@router.post("/{deployment_id}/keys", response_model=KeyCreated, status_code=201)
async def create_key(
    deployment_id: uuid.UUID, journal: JournalDep, data: KeyIn, scope: NsAdmin, db: Db
):
    deployment = await _get(db, journal, scope, deployment_id)
    try:
        key, token = await keys.issue(db, deployment, scope.user.id, expires_at=data.expires_at)
    except service.DeploymentError as exc:
        await db.rollback()
        raise _raise(exc) from exc
    await db.commit()
    return {**_key_out(key), "key": token}


@router.delete("/{deployment_id}/keys/{key_id}", status_code=204)
async def revoke_key(
    deployment_id: uuid.UUID, key_id: uuid.UUID, journal: JournalDep, scope: NsAdmin, db: Db
) -> None:
    """Acts on the next call made with the key."""
    deployment = await _get(db, journal, scope, deployment_id)
    key = await db.get(DeploymentKey, key_id)
    if key is None or key.deployment_id != deployment.id:
        raise HTTPException(404, detail="key_not_found")
    await keys.revoke(db, deployment, key, scope.user.id)
    await db.commit()
