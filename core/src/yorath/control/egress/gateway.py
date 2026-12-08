"""What a Namespace gateway gets from the core and what it sends back (decision 51).

The settings of one Namespace with decrypted secrets, for the gateway key of that Namespace only.
The events: a refusal, a new address of mode ``learn`` and a failure of a real system become audit
events; an allowed write becomes ``egress.allowed``, one per call; allowed reads go to the hourly
summary ``egress_flows``. A refusal of an unknown address and a learned address keep a resource
request for the admin. Only known fields of an event are kept: no token, secret, body or query
string enters the journal even if a gateway sent one.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.egress import service
from yorath.control.egress.service import EgressError
from yorath.control.journal import AuditEvent, AuditEventType, stage_audit
from yorath.control.journal.models import EgressFlow
from yorath.control.model import (
    Access,
    AuthScheme,
    EgressMode,
    EgressProtocol,
    EgressRequest,
    EgressResource,
    Namespace,
    RequestState,
    ResourceGroup,
)
from yorath.db import utcnow
from yorath.enforcement.secrets import DbSecretStore

SOURCE = "namespace"  # ``details.source`` of a gateway event; the node proxy writes none
EVENTS_PER_BATCH = 1_000
REQUEST_REASONS = frozenset({"no_resource", "dismissed"})
_TEXT = {"host": 255, "method": 16, "path": 500, "reason": 64, "resource": 63, "command": 32,
         "protocol": 16, "trace_id": 64, "error": 200}  # fmt: skip
_INT = ("port", "status", "count", "bytes")


async def by_key(session: AsyncSession, key: str) -> Namespace | None:
    """The Namespace a gateway key belongs to."""
    if not key.startswith(service.KEY_PREFIX):
        return None
    return await session.scalar(
        select(Namespace).where(Namespace.egress_key_hash == service.sha256(key))
    )


async def config(
    session: AsyncSession, secrets: DbSecretStore, namespace: Namespace
) -> dict[str, Any]:
    """The settings of the gateway of one Namespace. A disabled Namespace has mode ``off``."""
    mode = namespace.egress_mode if namespace.enabled else EgressMode.OFF
    out: dict[str, Any] = {
        "namespace": namespace.name, "mode": mode.value, "token": None, "resources": [],
        "dismissed": [],
    }  # fmt: skip
    if mode is EgressMode.OFF:
        return out  # nothing to decide by: no secret leaves the core for a gateway that is off
    if namespace.egress_token_hash is not None:
        out["token"] = await secrets.get(service.token_secret(namespace.id))
    for r in await service.in_namespace(session, namespace.id):
        out["resources"].append({
            "name": r.name, "hosts": list(r.hosts), "access": r.access.value,
            "protocol": r.protocol.value, "upstream": r.upstream, "listen_port": r.listen_port,
            "auth_scheme": r.auth_scheme.value, "auth_header": r.auth_header,
            "auth_prefix": r.auth_prefix, "paths": list(r.paths), "enabled": r.enabled,
            "managed": r.managed,
            "secret": await secrets.get(r.secret_ref) if r.secret_ref and r.enabled else None,
        })  # fmt: skip
    dismissed = await session.execute(
        select(EgressRequest.host, EgressRequest.port)
        .where(
            EgressRequest.namespace_id == namespace.id,
            EgressRequest.state == RequestState.DISMISSED,
        )
        .order_by(EgressRequest.host, EgressRequest.port)
    )
    out["dismissed"] = [[h, p] for h, p in dismissed.all()]
    return out


def _clean(event: dict[str, Any]) -> dict[str, Any]:
    """Known fields only, cut to size; a path loses its query string."""
    out: dict[str, Any] = {}
    for name, size in _TEXT.items():
        value = event.get(name)
        if isinstance(value, str) and value:
            out[name] = (value.split("?", 1)[0] if name == "path" else value)[:size]
    for name in _INT:
        value = event.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**62:
            out[name] = value
    return out


def _at(event: dict[str, Any], now: datetime) -> datetime:
    """The time the gateway saw it; a clock that is off does not write into the future or
    further back than the events can wait in a gateway."""
    try:
        at = datetime.fromtimestamp(float(event.get("at")), UTC)  # type: ignore[arg-type]
    except TypeError, ValueError, OverflowError, OSError:
        return now
    return min(max(at, now - timedelta(days=1)), now)


async def _request(
    session: AsyncSession, namespace_id: uuid.UUID, fields: dict[str, Any], at: datetime,
    learned: bool,
) -> bool:  # fmt: skip
    """Counts the call in the resource request of its address; ``True`` when the address is new."""
    host, port = fields.get("host"), fields.get("port")
    if not host or port is None:
        return False
    row = await session.scalar(
        select(EgressRequest)
        .where(
            EgressRequest.namespace_id == namespace_id, EgressRequest.host == host,
            EgressRequest.port == port,
        )
        .with_for_update()
    )  # fmt: skip
    count = max(1, fields.get("count", 1))
    if row is None:
        protocol = fields.get("protocol")
        session.add(
            EgressRequest(
                namespace_id=namespace_id,
                host=host,
                port=port,
                protocol=EgressProtocol(protocol)
                if protocol in set(EgressProtocol)
                else EgressProtocol.HTTP,
                state=RequestState.LEARNED if learned else RequestState.PENDING,
                hits=count,
                first_seen=at,
                last_seen=at,
            )  # fmt: skip
        )
        await session.flush()
        return True
    row.hits += count
    row.last_seen = max(row.last_seen, at)
    if row.state is RequestState.APPROVED and row.resource_id is None:
        row.state = RequestState.PENDING  # its resource was removed: the admin decides again
    elif row.state is RequestState.PENDING and learned:
        row.state = RequestState.LEARNED
    elif row.state is RequestState.LEARNED and not learned:
        row.state = RequestState.PENDING  # the Namespace is closed now and the address is refused
    return False


async def ingest(session: AsyncSession, namespace: Namespace, events: list[Any], node: str) -> int:
    """Stages the events of one gateway in the caller's transaction; the number taken."""
    now = utcnow()
    taken = 0
    for raw in events[:EVENTS_PER_BATCH]:
        if not isinstance(raw, dict):
            continue
        kind, fields, at = raw.get("type"), _clean(raw), _at(raw, now)
        details = {"source": SOURCE, **fields}
        common = {"namespace_id": namespace.id, "occurred_at": at, "details": details}
        if kind == "blocked":
            if fields.get("reason") in REQUEST_REASONS:
                await _request(session, namespace.id, fields, at, learned=False)
            stage_audit(session, AuditEventType.EGRESS_BLOCKED, **common)
        elif kind == "learned":
            if await _request(session, namespace.id, fields, at, learned=True):
                stage_audit(session, AuditEventType.EGRESS_LEARNED, **common)
        elif kind == "failed":
            stage_audit(session, AuditEventType.EGRESS_FAILED, **common)
        elif kind == "allowed":
            stage_audit(session, AuditEventType.EGRESS_ALLOWED, **common)
        elif kind == "read":
            await _flow(session, namespace, fields, at, node)
        else:
            continue
        taken += 1
    return taken


async def _flow(
    session: AsyncSession, namespace: Namespace, fields: dict[str, Any], at: datetime, node: str
) -> None:
    host = fields.get("host")
    if not host:
        return
    stmt = insert(EgressFlow).values(
        hour=at.replace(minute=0, second=0, microsecond=0), node=node,
        source_ip=f"ns:{namespace.name}", source=namespace.name, domain=host.lower(),
        requests=max(1, fields.get("count", 1)), blocked=0, bytes=fields.get("bytes", 0),
        first_at=at, last_at=at, namespace_id=namespace.id, resource=fields.get("resource"),
    )  # fmt: skip
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["hour", "node", "source_ip", "domain"],
            set_={
                "requests": EgressFlow.requests + stmt.excluded.requests,
                "bytes": EgressFlow.bytes + stmt.excluded.bytes,
                "last_at": stmt.excluded.last_at,
                "resource": stmt.excluded.resource,
            },
        )
    )


# ---- resource requests ---------------------------------------------------------------------------


@dataclass
class RequestView:
    id: uuid.UUID
    host: str
    port: int
    protocol: str
    state: str
    hits: int
    first_seen: datetime
    last_seen: datetime
    resource: str | None
    template: str | None  # a template of the catalog that would open the address: a hint


async def requests_of(session: AsyncSession, namespace_id: uuid.UUID) -> list[RequestView]:
    rows = await session.execute(
        select(EgressRequest, EgressResource.name)
        .outerjoin(EgressResource, EgressResource.id == EgressRequest.resource_id)
        .where(EgressRequest.namespace_id == namespace_id)
        .order_by(EgressRequest.last_seen.desc(), EgressRequest.host)
    )
    return [
        RequestView(
            id=r.id,
            host=r.host,
            port=r.port,
            protocol=r.protocol.value,
            state=r.state.value,
            hits=r.hits,
            first_seen=r.first_seen,
            last_seen=r.last_seen,
            resource=name,
            template=service.template_for(r.host),
        )  # fmt: skip
        for r, name in rows.all()
    ]


async def request_by_id(
    session: AsyncSession, namespace_id: uuid.UUID, request_id: uuid.UUID
) -> EgressRequest:
    row = await session.scalar(
        select(EgressRequest)
        .where(EgressRequest.id == request_id, EgressRequest.namespace_id == namespace_id)
        .with_for_update()
    )
    if row is None:
        raise EgressError(404, "not_found", "no such resource request here")
    return row


REFUSALS_SHOWN = 20


@dataclass
class RefusalView:
    at: datetime
    method: str | None
    path: str | None
    reason: str | None
    trace_id: str | None


async def refusals_of(session: AsyncSession, request: EgressRequest) -> list[RefusalView]:
    """The last refusals of the address of a resource request, newest first. The fields are the
    ones ``_clean`` kept: a path has no query string and nothing carries a token."""
    rows = await session.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.namespace_id == request.namespace_id,
            AuditEvent.event_type == AuditEventType.EGRESS_BLOCKED,
            AuditEvent.details["host"].astext == request.host,
            AuditEvent.details["port"].astext == str(request.port),
        )
        .order_by(AuditEvent.occurred_at.desc(), AuditEvent.id.desc())
        .limit(REFUSALS_SHOWN)
    )
    return [
        RefusalView(
            at=e.occurred_at,
            method=e.details.get("method"),
            path=e.details.get("path"),
            reason=e.details.get("reason"),
            trace_id=e.details.get("trace_id"),
        )
        for e in rows.all()
    ]


def _address(request: EgressRequest) -> str:
    return request.host if request.port in (80, 443) else f"{request.host}:{request.port}"


async def approve(
    session: AsyncSession,
    secrets: DbSecretStore,
    request: EgressRequest,
    actor_id: uuid.UUID | None,
    *,
    name: str,
    access: Access,
    kind: ResourceGroup = ResourceGroup.EXTERNAL_SERVICE,
    upstream: str | None = None,
    auth_scheme: AuthScheme = AuthScheme.NONE,
    auth_header: str | None = None,
    auth_prefix: str | None = None,
    secret: str | None = None,
    paths: list[str] | None = None,
) -> EgressResource:
    """Makes a resource of the requested address."""
    if request.state is RequestState.APPROVED and request.resource_id is not None:
        raise EgressError(409, "conflict", "the request is already approved")
    resource = await service.create(
        session, secrets, request.namespace_id, actor_id, name=name, kind=kind,
        hosts=[_address(request)], access=access, upstream=upstream, auth_scheme=auth_scheme,
        auth_header=auth_header, auth_prefix=auth_prefix, secret=secret, paths=paths,
    )  # fmt: skip
    request.state, request.resource_id, request.decided_by = (
        RequestState.APPROVED, resource.id, actor_id,
    )  # fmt: skip
    stage_audit(
        session, AuditEventType.EGRESS_REQUEST_APPROVED, namespace_id=request.namespace_id,
        actor_principal_id=actor_id,
        details={"host": request.host, "port": request.port, "resource": resource.name,
                 "access": access.value, "hits": request.hits},
    )  # fmt: skip
    await session.flush()
    return resource


async def dismiss(
    session: AsyncSession, request: EgressRequest, actor_id: uuid.UUID | None
) -> EgressRequest:
    """The address stays closed, in mode ``learn`` as well, and asks no more."""
    if request.state is RequestState.APPROVED and request.resource_id is not None:
        raise EgressError(409, "conflict", "the request is approved: remove its resource instead")
    request.state, request.decided_by = RequestState.DISMISSED, actor_id
    stage_audit(
        session, AuditEventType.EGRESS_REQUEST_DISMISSED, namespace_id=request.namespace_id,
        actor_principal_id=actor_id,
        details={"host": request.host, "port": request.port, "hits": request.hits},
    )  # fmt: skip
    await session.flush()
    return request


@dataclass
class FlowView:
    resource: str | None
    host: str
    requests: int
    bytes: int
    last_at: datetime


async def flows_of(session: AsyncSession, namespace_id: uuid.UUID, hours: int) -> list[FlowView]:
    """Allowed reads of the Namespace runtime for the last hours: resource → address."""
    from sqlalchemy import func

    since = (utcnow() - timedelta(hours=hours)).replace(minute=0, second=0, microsecond=0)
    rows = await session.execute(
        select(
            EgressFlow.resource, EgressFlow.domain, func.sum(EgressFlow.requests),
            func.sum(EgressFlow.bytes), func.max(EgressFlow.last_at),
        )
        .where(EgressFlow.namespace_id == namespace_id, EgressFlow.hour >= since)
        .group_by(EgressFlow.resource, EgressFlow.domain)
        .order_by(func.max(EgressFlow.last_at).desc())
        .limit(500)
    )  # fmt: skip
    return [FlowView(r, d, int(n), int(b), last) for r, d, n, b, last in rows.all()]


# ---- the node: desired gateways and their reports ------------------------------------------------

CERTIFICATE = "-----BEGIN CERTIFICATE-----"
STATES = frozenset({"starting", "running", "failed"})


async def desired(
    session: AsyncSession, secrets: DbSecretStore, core_url: str
) -> list[dict[str, Any]]:
    """The gateways the node service should run: one per enabled Namespace whose mode is not
    ``off``. An item carries the gateway key and the mail ports, and no secret of a resource."""
    out: list[dict[str, Any]] = []
    rows = await session.scalars(
        select(Namespace)
        .where(Namespace.egress_mode != EgressMode.OFF, Namespace.enabled.is_(True))
        .order_by(Namespace.name)
    )
    for namespace in rows.all():
        key = await secrets.get(service.key_secret(namespace.id))
        if key is None:
            continue
        mail = [
            r for r in await service.in_namespace(session, namespace.id)
            if r.protocol is not EgressProtocol.HTTP and r.enabled and r.listen_port
        ]  # fmt: skip
        out.append({
            "namespace": namespace.name, "key": key, "core_url": core_url,
            "mail": [{"port": r.listen_port, "upstream": r.upstream} for r in mail],
            "aliases": sorted({h for r in mail for h in r.hosts}),
        })  # fmt: skip
    return out


async def apply_reports(session: AsyncSession, reports: list[dict[str, Any]]) -> None:
    """What the node service says of the gateway containers → state and root certificate of the
    Namespaces. Only a certificate is stored: anything else in that field is dropped."""
    now = utcnow()
    by_name = {r.get("namespace"): r for r in reports if isinstance(r, dict)}
    rows = await session.scalars(select(Namespace).where(Namespace.egress_key_hash.is_not(None)))
    for namespace in rows.all():
        report = by_name.get(namespace.name)
        if namespace.egress_mode is EgressMode.OFF or report is None:
            namespace.egress_state = None
            continue
        state = report.get("state")
        namespace.egress_state = state if state in STATES else "failed"
        namespace.egress_reported_at = now
        ca = report.get("ca")
        if isinstance(ca, str) and ca.lstrip().startswith(CERTIFICATE) and "PRIVATE KEY" not in ca:
            namespace.egress_ca = ca[:8192]
