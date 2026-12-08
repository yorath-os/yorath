"""Reading the journal for the screen: names instead of ids, the Execution chain, the trace."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.journal.events import Decision
from yorath.control.journal.models import AuditEvent, TraceSpan
from yorath.control.model import (
    Agent,
    AgentRevision,
    ApiKey,
    DataAsset,
    DeploymentKey,
    Execution,
    ExecutionAttempt,
    ExecutionTrigger,
    Namespace,
    Principal,
)

MAX_DEPTH = 10


class EventOut(BaseModel):
    id: uuid.UUID
    occurred_at: datetime
    event_type: str
    namespace: str
    execution_id: uuid.UUID | None
    parent_execution_id: uuid.UUID | None
    actor: str | None
    effective_principal: str | None
    agent: str | None
    revision_no: int | None
    runtime: str | None
    model: str | None
    tool: str | None
    data_asset: str | None
    data_class: str | None
    decision: str | None
    reason: str | None
    cost_usd: Decimal | None
    control_level: str | None
    details: dict[str, Any]


class ChainItem(BaseModel):
    id: uuid.UUID
    parent_execution_id: uuid.UUID | None
    agent: str
    revision_no: int
    status: str
    trigger: str
    created_at: datetime
    finished_at: datetime | None
    actor: str | None
    effective_principal: str | None
    model: str | None
    max_data_class_seen: str | None
    api_key: str | None = None  # "name (prefix…)" of the key the /v1 call came with


class SpanOut(BaseModel):
    span_id: str
    parent_span_id: str | None
    execution_id: uuid.UUID
    name: str
    kind: str
    model: str | None
    status: str
    started_at: datetime
    ended_at: datetime | None
    attributes: dict[str, Any]


class RunStep(BaseModel):
    """One call of an external run (decision 50): a tool through a slot, a model, or a call refused
    before it reached either. Never a key, token or secret of a Connection."""

    at: datetime
    kind: str  # tool | llm | denied
    slot: str | None = None
    operation: str | None = None
    connection: str | None = None
    model: str | None = None
    decision: str  # permit | deny
    reason: str | None = None
    code: str | None = None
    data_class: str | None = None
    sources: list[str] = []
    documents: list[str] = []
    result_ids: dict[str, Any] = {}
    withheld: int | None = None
    replayed: bool = False
    # the outcome of a write: done, or unknown when the server did not answer in time
    result_state: str | None = None
    source_address: str | None = None


class RunOut(BaseModel):
    """What the journal shows of a run of an external workflow."""

    run: str | None  # X-Yorath-Run; None: one call without it
    deployment_id: uuid.UUID | None
    deployment_key: str | None  # its prefix
    service_account: str | None
    claimed: dict[str, str] | None
    claimed_note: str = "claimed, not verified"
    source_address: str | None
    previous_execution_id: uuid.UUID | None
    steps: list[RunStep]


class ExecutionDetail(BaseModel):
    chain: list[ChainItem]
    events: list[EventOut]
    spans: list[SpanOut]
    run: RunOut | None = None


async def _names(session: AsyncSession, column: Any, name: Any, ids: set[Any]) -> dict[Any, Any]:
    ids.discard(None)
    if not ids:
        return {}
    return {k: v for k, v in (await session.execute(select(column, name).where(column.in_(ids))))}


async def _events_out(session: AsyncSession, events: list[AuditEvent]) -> list[EventOut]:
    principals = await _names(
        session,
        Principal.id,
        Principal.display_name,
        {e.actor_principal_id for e in events} | {e.effective_principal_id for e in events},
    )
    agents = await _names(session, Agent.id, Agent.name, {e.agent_id for e in events})
    revisions = await _names(
        session,
        AgentRevision.id,
        AgentRevision.revision_no,
        {e.agent_revision_id for e in events},
    )
    assets = await _names(session, DataAsset.id, DataAsset.name, {e.data_asset_id for e in events})
    namespaces = await _names(
        session, Namespace.id, Namespace.name, {e.namespace_id for e in events}
    )
    return [
        EventOut(
            id=e.id,
            occurred_at=e.occurred_at,
            event_type=e.event_type.value,
            namespace=namespaces.get(e.namespace_id, ""),
            execution_id=e.execution_id,
            parent_execution_id=e.parent_execution_id,
            actor=principals.get(e.actor_principal_id),
            effective_principal=principals.get(e.effective_principal_id),
            agent=agents.get(e.agent_id),
            revision_no=revisions.get(e.agent_revision_id),
            runtime=e.runtime_type,
            model=e.model,
            tool=e.tool,
            data_asset=assets.get(e.data_asset_id),
            data_class=e.data_class.value if e.data_class else None,
            decision=e.decision.value if e.decision else None,
            reason=e.reason,
            cost_usd=e.cost_usd,
            control_level=e.control_level.value if e.control_level else None,
            details=e.details,
        )
        for e in events
    ]


async def list_events(
    session: AsyncSession,
    *,
    namespace_id: uuid.UUID | None,
    agent: str | None = None,
    user: uuid.UUID | None = None,
    decision: Decision | None = None,
    before: datetime | None = None,
    limit: int = 50,
) -> list[EventOut]:
    """``namespace_id`` None: every Namespace (the owner)."""
    query = select(AuditEvent).order_by(AuditEvent.occurred_at.desc()).limit(limit)
    if namespace_id is not None:
        query = query.where(AuditEvent.namespace_id == namespace_id)
    if agent:
        query = query.join(Agent, Agent.id == AuditEvent.agent_id).where(Agent.name == agent)
    if user:
        query = query.where(
            or_(AuditEvent.actor_principal_id == user, AuditEvent.effective_principal_id == user)
        )
    if decision:
        query = query.where(AuditEvent.decision == decision)
    if before:
        query = query.where(AuditEvent.occurred_at < before)
    return await _events_out(session, list((await session.scalars(query)).all()))


async def _chain_ids(session: AsyncSession, execution: Execution) -> list[uuid.UUID]:
    """The root and all descendants: a request by a child Execution gives the same chain."""
    root = execution
    for _ in range(MAX_DEPTH):
        if root.parent_execution_id is None:
            break
        parent = await session.get(Execution, root.parent_execution_id)
        if parent is None:
            break
        root = parent
    ids, frontier = [root.id], [root.id]
    for _ in range(MAX_DEPTH):
        frontier = list(
            (
                await session.scalars(
                    select(Execution.id).where(Execution.parent_execution_id.in_(frontier))
                )
            ).all()
        )
        if not frontier:
            break
        ids += frontier
    return ids


async def execution_detail(session: AsyncSession, execution: Execution) -> ExecutionDetail:
    ids = await _chain_ids(session, execution)
    rows = (
        await session.execute(
            select(
                Execution,
                Agent.name,
                AgentRevision.revision_no,
                ExecutionAttempt.model,
                ApiKey.name,
                ApiKey.prefix,
            )
            .join(AgentRevision, AgentRevision.id == Execution.agent_revision_id)
            .outerjoin(ApiKey, ApiKey.id == Execution.api_key_id)
            .join(Agent, Agent.id == AgentRevision.agent_id)
            .outerjoin(
                ExecutionAttempt,
                (ExecutionAttempt.execution_id == Execution.id)
                & (ExecutionAttempt.attempt_no == 1),
            )
            .where(Execution.id.in_(ids), Execution.namespace_id == execution.namespace_id)
            .order_by(Execution.created_at)
        )
    ).all()
    principals = await _names(
        session,
        Principal.id,
        Principal.display_name,
        {e.initiated_by_principal_id for e, *_ in rows}
        | {e.effective_principal_id for e, *_ in rows},
    )
    events = (
        await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.execution_id.in_(ids),
                AuditEvent.namespace_id == execution.namespace_id,
            )
            .order_by(AuditEvent.occurred_at)
        )
    ).all()
    spans = (
        await session.scalars(
            select(TraceSpan)
            .where(
                TraceSpan.execution_id.in_(ids), TraceSpan.namespace_id == execution.namespace_id
            )
            .order_by(TraceSpan.started_at)
        )
    ).all()
    run = (
        await _run(session, execution, list(events), list(spans), principals)
        if execution.trigger is ExecutionTrigger.EXTERNAL
        else None
    )
    return ExecutionDetail(
        run=run,
        chain=[
            ChainItem(
                id=e.id,
                parent_execution_id=e.parent_execution_id,
                agent=name,
                revision_no=revision_no,
                status=e.status.value,
                trigger=e.trigger.value,
                created_at=e.created_at,
                finished_at=e.finished_at,
                actor=principals.get(e.initiated_by_principal_id),
                effective_principal=principals.get(e.effective_principal_id),
                model=model,
                max_data_class_seen=e.max_data_class_seen.value if e.max_data_class_seen else None,
                api_key=f"{key_name} ({key_prefix}…)" if key_name else None,
            )
            for e, name, revision_no, model, key_name, key_prefix in rows
        ],
        events=await _events_out(session, list(events)),
        spans=[
            SpanOut(
                span_id=s.span_id,
                parent_span_id=s.parent_span_id,
                execution_id=s.execution_id,
                name=s.name,
                kind=s.kind.value,
                model=s.model,
                status=s.status.value,
                started_at=s.started_at,
                ended_at=s.ended_at,
                attributes=s.attributes,
            )
            for s in spans
        ],
    )


def _operation(slot: str | None, raw: Any) -> str | None:
    """``<slot>.<operation>`` as the workflow calls it: ``contracts.search``, not the tool."""
    from yorath.control.deployments.bindings import OPERATION_TOOLS

    if not raw:
        return None
    name = str(raw).rsplit(".", 1)[-1].split("__")[-1]
    name = {tool: op for op, tool in OPERATION_TOOLS.items()}.get(name, name)
    return f"{slot}.{name}" if slot else name


def _step_of_span(span: TraceSpan) -> RunStep | None:
    a = span.attributes or {}
    if span.kind.value == "llm":
        return RunStep(
            at=span.started_at, kind="llm", model=span.model or a.get("gen_ai.request.model"),
            decision="permit", data_class=a.get("yorath.data_class"),
        )  # fmt: skip
    if span.kind.value != "tool":
        return None
    code = a.get("yorath.result.code")
    denied = code == "runtime_class_exceeded"
    state = a.get("yorath.idempotency.state") or (
        "unknown" if a.get("yorath.result.outcome") == "unknown"
        else "done" if a.get("yorath.idempotency.key") else None
    )  # fmt: skip
    slot = a.get("yorath.slot")
    operation = a.get("yorath.operation") or a.get("gen_ai.tool.name")
    return RunStep(
        at=span.started_at, kind="tool", slot=slot,
        operation=_operation(slot, operation),
        connection=a.get("yorath.connection"),
        decision="deny" if denied else "permit", code=code,
        data_class=a.get("yorath.tool.data_class"),
        sources=list(a.get("yorath.assets.allowed") or []),
        documents=list(a.get("yorath.documents") or []),
        result_ids=dict(a.get("yorath.result.ids") or {}),
        withheld=a.get("yorath.withheld"), replayed=bool(a.get("yorath.replayed")),
        result_state=state, source_address=a.get("yorath.source_address"),
    )  # fmt: skip


async def _run(
    session: AsyncSession,
    execution: Execution,
    events: list[AuditEvent],
    spans: list[TraceSpan],
    principals: dict[Any, Any],
) -> RunOut:
    key = (
        await session.get(DeploymentKey, execution.deployment_key_id)
        if execution.deployment_key_id
        else None
    )
    steps = [step for s in spans if s.execution_id == execution.id
             and (step := _step_of_span(s)) is not None]  # fmt: skip
    for e in events:
        # a call refused before the tool and the model has no span: its audit is the step
        if e.execution_id != execution.id or e.decision is not Decision.DENY or not e.tool:
            continue
        details = e.details or {}
        if details.get("code") == "runtime_class_exceeded" and details.get("withheld"):
            continue  # a passage held back inside a call that did happen: shown on its step
        slot = details.get("slot")
        operation = details.get("operation")
        steps.append(
            RunStep(
                at=e.occurred_at, kind="denied", slot=slot,
                operation=_operation(slot, operation or e.tool),
                connection=details.get("connection"), model=e.model, decision="deny",
                reason=e.reason, code=details.get("code") or "policy_denied",
                data_class=e.data_class.value if e.data_class else None,
            )
        )  # fmt: skip
    steps.sort(key=lambda s: s.at)
    return RunOut(
        run=execution.correlation_id, deployment_id=execution.deployment_id,
        deployment_key=f"{key.prefix}…" if key else None,
        service_account=principals.get(execution.effective_principal_id),
        claimed=execution.claimed_context, source_address=execution.source_address,
        previous_execution_id=execution.previous_execution_id, steps=steps,
    )  # fmt: skip
