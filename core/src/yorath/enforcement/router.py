"""``/policies`` of the request Namespace for its ``admin``; ``/authz/check`` likewise."""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from yorath.control.identity.deps import Db
from yorath.control.model import Policy
from yorath.control.namespaces.scope import NsAdmin
from yorath.db import utcnow
from yorath.enforcement.pdp import (
    AuthzRequest,
    CedarPDP,
    Decision,
    EntityRef,
    PolicyValidationError,
)
from yorath.enforcement.policy_store import combine

router = APIRouter(tags=["policy"])


class PolicyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    cedar: str
    enabled: bool
    description: str | None
    updated_at: datetime | None


class PolicyIn(BaseModel):
    cedar: str = Field(max_length=100_000)
    enabled: bool = True


class CheckRequest(BaseModel):
    """A PDP request without a Namespace: the check runs in the request Namespace."""

    principal: EntityRef
    action: str
    resource: EntityRef
    context: dict[str, Any] = {}


class AuthzCheck(BaseModel):
    request: CheckRequest
    entities: list[dict[str, Any]]


@router.get("/policies", response_model=list[PolicyOut])
async def list_policies(scope: NsAdmin, db: Db):
    return (
        await db.scalars(
            select(Policy).where(Policy.namespace_id == scope.namespace_id).order_by(Policy.name)
        )
    ).all()


@router.put("/policies/{name}", response_model=PolicyOut)
async def put_policy(name: str, data: PolicyIn, scope: NsAdmin, db: Db, request: Request):
    """Changes the policy of this Namespace only: other Namespaces keep their own copy."""
    rows = {
        p.name: p
        for p in (
            await db.scalars(select(Policy).where(Policy.namespace_id == scope.namespace_id))
        ).all()
    }
    parts = {n: p.cedar for n, p in rows.items() if p.enabled and n != name}
    if data.enabled:
        parts[name] = data.cedar
    pdp: CedarPDP = request.app.state.pdp
    try:
        pdp.load(scope.namespace_id, combine(parts))
    except PolicyValidationError as exc:
        raise HTTPException(422, detail={"code": "invalid_policy", "errors": exc.errors}) from exc
    row = rows.get(name)
    if row is None:
        row = Policy(
            namespace_id=scope.namespace_id, name=name, cedar=data.cedar, enabled=data.enabled,
            description="custom",
        )  # fmt: skip
        db.add(row)
    else:
        row.cedar, row.enabled, row.updated_at = data.cedar, data.enabled, utcnow()
        if (row.description or "").startswith("builtin:"):
            row.description = "custom"
    await db.commit()
    return row


@router.post("/authz/check", response_model=Decision)
async def authz_check(data: AuthzCheck, scope: NsAdmin, request: Request):
    pdp: CedarPDP = request.app.state.pdp
    try:
        # always the policy set of the request Namespace, whatever the body names
        request_ = AuthzRequest(namespace_id=scope.namespace_id, **data.request.model_dump())
        return pdp.authorize(request_, data.entities)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
