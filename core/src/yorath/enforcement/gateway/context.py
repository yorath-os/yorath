"""The Execution context is the only "currency" of the Gateway: who, through which agent, with which
class.

Creates the Execution and its attempt, accumulates usage and data class, finalizes any outcome
and closes Executions interrupted by a core restart.
"""

import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import AgentCard, parse_agent_file
from yorath.control.deployments.bindings import Bindings
from yorath.control.deployments.service import bindings_of, card_of, deployment_of
from yorath.control.journal import AuditEventType, ControlLevel, Journal, stage_audit
from yorath.control.model import (
    Agent,
    AgentRevision,
    AttemptStatus,
    DataClass,
    Deployment,
    DeploymentStatus,
    Execution,
    ExecutionAttempt,
    ExecutionStatus,
    ExecutionTrigger,
    ModelResource,
    Namespace,
    Principal,
    User,
)
from yorath.db import utcnow
from yorath.enforcement.gateway.errors import GatewayError
from yorath.enforcement.gateway.tokens import revoke_execution_tokens
from yorath.enforcement.namespaces import namespace_roles

ATTEMPT_STATUS = {
    ExecutionStatus.SUCCEEDED: AttemptStatus.SUCCEEDED,
    ExecutionStatus.DENIED: AttemptStatus.FAILED,
    ExecutionStatus.FAILED: AttemptStatus.FAILED,
    ExecutionStatus.TIMEOUT: AttemptStatus.TIMEOUT,
    ExecutionStatus.CONFIG_ERROR: AttemptStatus.CONFIG_ERROR,
    ExecutionStatus.CANCELLED: AttemptStatus.CANCELLED,
}
UNFINISHED = (ExecutionStatus.CREATED, ExecutionStatus.QUEUED, ExecutionStatus.RUNNING)


@dataclass
class ExecutionContext:
    execution: Execution
    attempt: ExecutionAttempt
    deployment: Deployment
    actor: Principal
    effective_principal: Principal
    agent: Agent
    revision: AgentRevision
    card: AgentCard
    body: str
    control_level: ControlLevel
    max_data_class_seen: DataClass | None = None
    root_span_id: str | None = None
    unavailable_tools: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    cost_usd: Decimal = Decimal(0)
    model: ModelResource | None = None
    finished: bool = False
    # False: the trace gets no prompt, answer or call arguments (model endpoint: client text)
    record_content: bool = True
    # the effective principal's roles in the run's Namespace, for Cedar (empty for a service)
    principal_roles: frozenset[str] = frozenset()
    # what the run may use: the slots of its revision bound by its Deployment (decision 48)
    bindings: Bindings = field(default_factory=Bindings)
    # the Connection of the call in progress, by slot, for a built-in server in this process; the
    # Gateway sets it for the call and takes it away after (decision 49)
    call_connections: dict[str, Any] = field(default_factory=dict, repr=False)
    # a workflow outside Yorath (decision 50): the highest class its runtime may receive; a
    # passage, document or result above it is withheld
    runtime_ceiling: DataClass | None = None

    def connection(self, slot: str) -> Any:
        """The ``ConnectionHandle`` of the call through the slot, or ``None``."""
        return self.call_connections.get(slot)

    @property
    def execution_id(self) -> uuid.UUID:
        return self.execution.id

    @property
    def namespace_id(self) -> uuid.UUID:
        """The Namespace of the run: from its Deployment, never from the request (decision 47)."""
        return self.execution.namespace_id

    @property
    def context_class(self) -> DataClass:
        return self.max_data_class_seen or DataClass.PUBLIC

    def raise_class(self, data_class: DataClass | None) -> bool:
        """The label follows the data: the class only grows. Returns whether it changed."""
        if data_class is None or (
            self.max_data_class_seen is not None and data_class <= self.max_data_class_seen
        ):
            return False
        self.max_data_class_seen = data_class
        return True

    def add_usage(self, usage: dict[str, Any], cost: Decimal) -> None:
        for key in ("input_tokens", "output_tokens"):
            if usage.get(key):
                self.usage[key] = self.usage.get(key, 0) + int(usage[key])
        self.usage["calls"] = self.usage.get("calls", 0) + 1
        self.cost_usd += cost

    def audit_fields(self) -> dict[str, Any]:
        return dict(
            execution_id=self.execution.id,
            namespace_id=self.execution.namespace_id,
            actor_principal_id=self.actor.id,
            effective_principal_id=self.effective_principal.id,
            agent_id=self.agent.id,
            agent_revision_id=self.revision.id,
            runtime_type=self.card.runtime,
            control_level=self.control_level,
            parent_execution_id=self.execution.parent_execution_id,
        )


async def agent_deployment(
    session: AsyncSession, agent: Agent, namespace_id: uuid.UUID
) -> Deployment | None:
    """The agent's Deployment in the Namespace (one per Namespace)."""
    return await deployment_of(session, agent.id, namespace_id)


async def _reject(
    session: AsyncSession, agent: Agent, namespace_id: uuid.UUID, code: str, message: str
) -> GatewayError:
    """A run refused before any Execution and before the PDP: the reason is in the audit."""
    stage_audit(
        session, AuditEventType.EXECUTION_REJECTED,
        namespace_id=namespace_id, agent_id=agent.id, reason=code, details={"agent": agent.name},
    )  # fmt: skip
    await session.commit()
    return GatewayError(code, message)


async def load_agent(
    session: AsyncSession,
    name: str,
    agents_dir: Path,
    namespace_id: uuid.UUID,
    *,
    allow_disabled: bool = False,
) -> tuple[Agent, AgentRevision, AgentCard, str, Deployment]:
    """Agent, the revision of its Deployment in the Namespace, its header and instructions, and
    the Deployment; errors are ``GatewayError`` with a code. An agent without an activated
    Deployment in the Namespace is not found there; a disabled Namespace runs nothing.

    The header comes from the revision as stored, so a pinned Deployment keeps the slots of its
    revision; the instructions come from the file (the database does not keep the text).
    ``allow_disabled`` is for a denial that must stay a ``denied`` Execution in the journal
    (a model call by a disabled connected agent).
    """
    agent = await session.scalar(select(Agent).where(Agent.name == name))
    if agent is None:
        raise GatewayError("agent_not_found", f"agent {name} is not registered")
    deployment = await agent_deployment(session, agent, namespace_id)
    if deployment is None or deployment.status is DeploymentStatus.DRAFT:
        raise GatewayError("agent_not_found", f"agent {name} is not deployed in this Namespace")
    namespace = await session.get(Namespace, namespace_id)
    if namespace is None or not namespace.enabled:
        raise await _reject(
            session, agent, namespace_id, "namespace_disabled", "the Namespace is disabled"
        )
    if not agent.enabled and not allow_disabled:
        raise GatewayError("agent_disabled", f"agent {name} is disabled by the owner")
    if deployment.status is DeploymentStatus.DISABLED and not allow_disabled:
        raise GatewayError("agent_disabled", f"agent {name} is disabled in this Namespace")
    rev = await session.get(AgentRevision, deployment.agent_revision_id)
    if rev is None:
        raise GatewayError("agent_not_found", f"agent {name} has no revision")
    path = agents_dir / rev.path
    if not path.is_file():
        raise GatewayError("agent_file_missing", f"agent file {rev.path} not found")
    try:
        card = card_of(rev)
    except ValueError as exc:
        raise GatewayError("config_error", f"revision {rev.revision_no}: {exc}") from exc
    return agent, rev, card, parse_agent_file(path).body.strip(), deployment


async def open_context(
    session: AsyncSession,
    journal: Journal,
    *,
    agent: Agent,
    revision: AgentRevision,
    card: AgentCard,
    body: str,
    deployment: Deployment,
    actor: Principal,
    effective_principal: Principal,
    trigger: ExecutionTrigger,
    control_level: ControlLevel = ControlLevel.TOOL,
    parent: Execution | None = None,
    api_key: Any = None,
) -> ExecutionContext:
    """A ``running`` Execution with one attempt; a child inherits the parent class (§9)."""
    if parent is not None and parent.namespace_id != deployment.namespace_id:
        raise GatewayError("agent_not_found", f"agent {agent.name} is not in this Namespace")
    roles: frozenset[str] = frozenset()
    if isinstance(effective_principal, User):
        # only a member may use the agents of a Namespace; the owner is a member everywhere
        found = await namespace_roles(session, effective_principal, deployment.namespace_id)
        if found is None:
            raise GatewayError("agent_not_found", f"agent {agent.name} is not in this Namespace")
        roles = found
    degraded = deployment.status is DeploymentStatus.DEGRADED
    execution = Execution(
        namespace_id=deployment.namespace_id,
        deployment_id=deployment.id,
        agent_revision_id=revision.id,
        initiated_by_principal_id=actor.id,
        effective_principal_id=effective_principal.id,
        parent_execution_id=parent.id if parent else None,
        trigger=trigger,
        status=ExecutionStatus.RUNNING,
        max_data_class_seen=parent.max_data_class_seen if parent else None,
        api_key_id=api_key.id if api_key is not None else None,
    )
    session.add(execution)
    await session.flush()
    attempt = ExecutionAttempt(
        execution_id=execution.id,
        attempt_no=1,
        status=AttemptStatus.RUNNING,
        started_at=utcnow(),
    )
    session.add(attempt)
    await session.commit()
    ctx = ExecutionContext(
        execution=execution,
        attempt=attempt,
        deployment=deployment,
        actor=actor,
        effective_principal=effective_principal,
        agent=agent,
        revision=revision,
        card=card,
        body=body,
        control_level=control_level,
        max_data_class_seen=execution.max_data_class_seen,
        principal_roles=roles,
        bindings=await bindings_of(session, deployment, card),
    )
    # which key the /v1 call came with: name and visible prefix, not the value
    extra = {"details": {"api_key": f"{api_key.name} ({api_key.prefix}…)"}} if api_key else {}
    await journal.audit(AuditEventType.EXECUTION_STARTED, **ctx.audit_fields(), **extra)
    if degraded:
        # a degraded Deployment starts no work: the attempt is a config error with the codes
        codes = ", ".join(f"{p['slot']}: {p['code']}" for p in deployment.problems) or "degraded"
        message = f"the Deployment of {agent.name} needs attention ({codes})"
        await finish(ctx, session, journal, ExecutionStatus.CONFIG_ERROR, error=message)
        raise GatewayError("config_error", message)
    return ctx


async def finish(
    ctx: ExecutionContext,
    session: AsyncSession,
    journal: Journal,
    status: ExecutionStatus,
    *,
    error: str | None = None,
) -> None:
    """Closes the attempt and the Execution with accumulated usage, cost and class; idempotent."""
    if ctx.finished:
        return
    ctx.finished = True
    now = utcnow()
    await session.execute(
        update(ExecutionAttempt)
        .where(ExecutionAttempt.id == ctx.attempt.id)
        .values(
            status=ATTEMPT_STATUS.get(status, AttemptStatus.FAILED),
            finished_at=now,
            usage=ctx.usage or None,
            cost_usd=ctx.cost_usd,
            cost_estimated=True,
            error_message=(error or None) and str(error)[:2000],
            model_resource_id=ctx.model.id if ctx.model else None,
            model=ctx.model.model_id if ctx.model else None,
        )
    )
    await session.execute(
        update(Execution)
        .where(Execution.id == ctx.execution.id)
        .values(status=status, finished_at=now, max_data_class_seen=ctx.max_data_class_seen)
    )
    await session.commit()
    await revoke_execution_tokens(session, journal, ctx.audit_fields(), ctx.execution_id)
    await journal.audit(
        AuditEventType.EXECUTION_FINISHED,
        **ctx.audit_fields(),
        cost_usd=ctx.cost_usd,
        details={"status": status.value, "usage": ctx.usage, "error": error},
    )


class ContextRegistry:
    """Active contexts of the process: core tools find their Execution through ``meta``. Two
    calls of one external run may be in flight at once, each with its own context."""

    def __init__(self) -> None:
        self._items: dict[uuid.UUID, list[ExecutionContext]] = {}

    def add(self, ctx: ExecutionContext) -> None:
        self._items.setdefault(ctx.execution_id, []).append(ctx)

    def get(self, execution_id: uuid.UUID) -> ExecutionContext | None:
        found = self._items.get(execution_id)
        return found[-1] if found else None

    def remove(self, execution_id: uuid.UUID, ctx: ExecutionContext | None = None) -> None:
        """Forgets ``ctx`` (the last one added when not named)."""
        found = self._items.get(execution_id)
        if not found:
            return
        if ctx is None:
            found.pop()
        else:
            found[:] = [c for c in found if c is not ctx]
        if not found:
            del self._items[execution_id]

    def __len__(self) -> int:
        return len(self._items)


SWEEP_REASON = "interrupted by a core restart"


async def sweep_unfinished(session: AsyncSession, journal: Journal | None = None) -> int:
    """On core start: anything left ``running`` by the previous process becomes ``cancelled``. A
    run of an external workflow is not: nothing of it was in the process, it closes when idle."""
    rows = (
        await session.scalars(
            select(Execution).where(
                Execution.status.in_(UNFINISHED), Execution.trigger != ExecutionTrigger.EXTERNAL
            )
        )
    ).all()
    now = utcnow()
    for execution in rows:
        execution.status, execution.finished_at = ExecutionStatus.CANCELLED, now
        await session.execute(
            update(ExecutionAttempt)
            .where(
                ExecutionAttempt.execution_id == execution.id,
                ExecutionAttempt.status == AttemptStatus.RUNNING,
            )
            .values(status=AttemptStatus.CANCELLED, finished_at=now, error_message=SWEEP_REASON)
        )
    await session.commit()
    if journal is not None:
        for execution in rows:
            await journal.audit(
                AuditEventType.EXECUTION_FINISHED,
                execution_id=execution.id,
                namespace_id=execution.namespace_id,
                actor_principal_id=execution.initiated_by_principal_id,
                effective_principal_id=execution.effective_principal_id,
                details={"status": ExecutionStatus.CANCELLED.value, "error": SWEEP_REASON},
            )
    return len(rows)
