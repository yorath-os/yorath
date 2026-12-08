"""``/egress-gateway``: what a Namespace gateway reads and writes, by its gateway key.

The key names the Namespace; nothing in the request picks another one. A request that names
another Namespace is refused and written to the audit of the key's Namespace. The key opens these
two routes and nothing else of the core.
"""

import hashlib
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

from yorath.control.egress import gateway
from yorath.control.identity.deps import Db, JournalDep
from yorath.control.journal import AuditEventType
from yorath.control.model import Namespace

router = APIRouter(prefix="/egress-gateway", tags=["egress-gateway"])


async def _namespace(
    request: Request, db: Db, journal: JournalDep,
    namespace: Annotated[str | None, Query(max_length=63)] = None,
) -> Namespace:  # fmt: skip
    scheme, _, key = (request.headers.get("Authorization") or "").partition(" ")
    row = await gateway.by_key(db, key.strip()) if scheme.lower() == "bearer" else None
    if row is None:
        raise HTTPException(401, detail="invalid_gateway_key")
    if namespace is not None and namespace != row.name:
        await journal.audit(
            AuditEventType.EGRESS_GATEWAY_DENIED, namespace_id=row.id,
            details={"asked": namespace, "route": request.url.path},
        )  # fmt: skip
        raise HTTPException(403, detail="forbidden")
    return row


GatewayNamespace = Annotated[Namespace, Depends(_namespace)]


class Events(BaseModel):
    namespace: str | None = None
    # anything that is not an event is skipped: one bad item must not make the gateway resend
    # the whole batch forever
    events: list[Any]


@router.get("/config")
async def get_config(ns: GatewayNamespace, db: Db, request: Request):
    """The settings of the gateway of this Namespace. ``ETag`` is the hash of the settings: an
    unchanged answer is ``304`` and carries no secret again."""
    body = json.dumps(
        await gateway.config(db, request.app.state.secrets, ns), sort_keys=True
    ).encode()
    etag = '"' + hashlib.sha256(body).hexdigest() + '"'
    headers = {"ETag": etag, "Cache-Control": "no-store"}
    if request.headers.get("If-None-Match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@router.post("/events", status_code=202)
async def post_events(
    data: Events, ns: GatewayNamespace, db: Db, journal: JournalDep, request: Request
):
    if data.namespace is not None and data.namespace != ns.name:
        await journal.audit(
            AuditEventType.EGRESS_GATEWAY_DENIED, namespace_id=ns.id,
            details={"asked": data.namespace, "route": request.url.path},
        )  # fmt: skip
        raise HTTPException(403, detail="forbidden")
    taken = await gateway.ingest(db, ns, data.events, request.app.state.settings.node_name)
    await db.commit()
    return {"taken": taken}
