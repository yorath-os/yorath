"""``/journal``: the Journal screen, read-only.

An ``admin`` of a Namespace sees the records of that Namespace (header ``X-Yorath-Namespace``);
the owner sees every Namespace and may filter by one (``namespace``). A record of another
Namespace asked for by id is answered like a missing one."""

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import func, select

from yorath.control.identity.deps import CurrentUser, Db, JournalDep, Owner
from yorath.control.journal import views
from yorath.control.journal.events import Decision
from yorath.control.journal.models import EgressFlow
from yorath.control.model import DEFAULT_NAMESPACE, Execution, User
from yorath.control.namespaces.scope import NAMESPACE_HEADER, require_role, scope_for
from yorath.control.namespaces.service import InstallationScope
from yorath.db import utcnow
from yorath.enforcement.namespaces import MANAGE, NotFound, ResourceKind, resolve

router = APIRouter(prefix="/journal", tags=["journal"])


async def _journal_scope(
    request: Request, user: User, db: Db, namespace: str | None
) -> InstallationScope | Any:
    """The owner: every Namespace, or the one of the ``namespace`` filter; anyone else: the
    request Namespace, with ``admin`` there."""
    if user.role == "owner":
        return await scope_for(db, user, namespace) if namespace else InstallationScope(user)
    scope = await scope_for(db, user, request.headers.get(NAMESPACE_HEADER) or DEFAULT_NAMESPACE)
    require_role(scope, ["admin"])
    return scope


@router.get("/events", response_model=list[views.EventOut])
async def list_events(
    user: CurrentUser,
    db: Db,
    request: Request,
    namespace: Annotated[str | None, Query(max_length=63)] = None,
    agent: str | None = None,
    principal: Annotated[uuid.UUID | None, Query(alias="user")] = None,
    decision: Decision | None = None,
    before: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    scope = await _journal_scope(request, user, db, namespace)
    return await views.list_events(
        db, namespace_id=scope.namespace_id, agent=agent, user=principal, decision=decision,
        before=before, limit=limit,
    )  # fmt: skip


@router.get("/egress")
async def egress_flows(_: Owner, db: Db, hours: Annotated[int, Query(ge=1, le=24 * 30)] = 24):
    """Node network (change node-egress): source → domain for the last hours, denials separately."""
    since = utcnow() - timedelta(hours=hours)
    rows = (
        await db.execute(
            select(
                EgressFlow.node, EgressFlow.source, EgressFlow.domain,
                func.sum(EgressFlow.requests), func.sum(EgressFlow.blocked),
                func.sum(EgressFlow.bytes), func.max(EgressFlow.last_at),
            )
            .where(EgressFlow.hour >= since.replace(minute=0, second=0, microsecond=0))
            .group_by(EgressFlow.node, EgressFlow.source, EgressFlow.domain)
            .order_by(func.max(EgressFlow.last_at).desc())
            .limit(500)
        )
    ).all()  # fmt: skip
    return [
        {"node": n, "source": s, "domain": d, "requests": int(r), "blocked": int(b),
         "bytes": int(by), "last_at": last}
        for n, s, d, r, b, by, last in rows
    ]  # fmt: skip


@router.get("/executions/{execution_id}", response_model=views.ExecutionDetail)
async def execution_detail(
    execution_id: uuid.UUID,
    user: CurrentUser,
    db: Db,
    journal: JournalDep,
    request: Request,
    namespace: Annotated[str | None, Query(max_length=63)] = None,
):
    scope = await _journal_scope(request, user, db, namespace)
    try:
        execution: Execution = await resolve(
            db, journal, scope, ResourceKind.EXECUTION, execution_id, MANAGE
        )
    except NotFound:
        raise HTTPException(404, detail="execution_not_found") from None
    return await views.execution_detail(db, execution)
