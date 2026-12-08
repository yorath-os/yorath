"""Where a key of a Namespace may be presented (decision 51, change namespace-key-boundary).

While the gateway of a Namespace is on (``enforce`` or ``learn``), its keys - Deployment keys and
the API keys of users - are taken only from calls that came through that gateway: a key that
leaked out of the network of the Namespace opens nothing. With the gateway ``off`` (``default``
and any Namespace without a runtime behind a gateway) a key works directly.

The gateway proves itself: on a call through the resource ``yorath`` it sets
``X-Yorath-Gateway-Key`` to its gateway key, the one it gets its settings with. A name in a header
would be forged by anyone who reaches the core directly. A key of another Namespace presented
through a gateway is refused as well: the runtime of one client does not use the key of another.
"""

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.egress import gateway as egress_gateway
from yorath.control.journal import AuditEventType, Decision
from yorath.control.model import EgressMode, Namespace
from yorath.enforcement.nsgateway.rules import GATEWAY_HEADER

REQUIRED = "gateway_required"
FOREIGN = "key_of_another_namespace"
DETAILS = {
    REQUIRED: "the gateway of the Namespace is on: its keys work only through that gateway",
    FOREIGN: "the key belongs to another Namespace than the gateway the call came through",
}


async def refusal(
    request: Request, db: AsyncSession, namespace_id: uuid.UUID, **key: Any
) -> str | None:
    """The code of the refusal when the key of ``namespace_id`` may not be used where this call
    came from; ``None`` when it may. The refusal is in the journal of the key's Namespace (and of
    the gateway's, when the call came through another one). ``key`` is what that journal says
    about the key: its prefix, its Deployment."""
    presented = request.headers.get(GATEWAY_HEADER)
    through = await egress_gateway.by_key(db, presented) if presented else None
    if through is None:
        own = await db.get(Namespace, namespace_id)
        if own is None or own.egress_mode is EgressMode.OFF:
            return None
        code = REQUIRED
    elif through.id == namespace_id:
        return None
    else:
        code = FOREIGN
    call = {
        "source": "namespace", "resource": "yorath", "reason": code,
        "method": request.method, "path": request.url.path,
    }  # fmt: skip
    journal = request.app.state.journal
    if through is not None:
        await journal.audit(
            AuditEventType.EGRESS_BLOCKED, namespace_id=through.id, decision=Decision.DENY,
            reason=DETAILS[code], details=call,
        )  # fmt: skip
    address = request.client.host if request.client else None
    await journal.audit(
        AuditEventType.EGRESS_BLOCKED, namespace_id=namespace_id, decision=Decision.DENY,
        reason=DETAILS[code] if through is None
        else "a key of this Namespace was presented through the gateway of another Namespace",
        details={**call, "address": address, **{k: v for k, v in key.items() if v is not None}},
    )  # fmt: skip
    return code
