"""Runs of an external workflow (decision 50): Executions with the trigger ``external``.

Calls with the same ``X-Yorath-Run`` in one Deployment become steps of one Execution; a call
without the header is an Execution of its own. The correlation id groups the journal and gives no
rights: the run always acts as the service account of the Deployment (mode ``autonomous``), in its
Namespace, with its bindings. What the workflow says about the ticket and the person behind it is
kept as ``claimed_context`` and never used for a decision.

A run closes after ``gateway.external_run_idle_seconds`` without a call. The core keeps nothing of
a run in memory: the time of the last call is in the database, and the close is a periodic job
that only the process holding a Postgres advisory lock performs, so several core processes close
each run once. A call with the id of a closed run starts a new one that points at it.
"""

import asyncio
import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from yorath.control.deployments import keys
from yorath.control.deployments.external import ceiling_of
from yorath.control.deployments.service import bindings_of
from yorath.control.journal import AuditEventType, ControlLevel, Journal
from yorath.control.model import (
    AttemptStatus,
    Deployment,
    DeploymentKey,
    Execution,
    ExecutionAttempt,
    ExecutionStatus,
    ExecutionTrigger,
)
from yorath.db import utcnow
from yorath.enforcement.gateway.context import ExecutionContext, load_agent
from yorath.enforcement.gateway.errors import GatewayError

log = logging.getLogger(__name__)

RUN_HEADER = "X-Yorath-Run"
CLAIMED_HEADERS = {"subject": "X-Yorath-Claimed-Subject", "thread": "X-Yorath-Claimed-Thread"}
MAX_RUN_ID = 128
MAX_CLAIM = 200
# pg_try_advisory_xact_lock key of the job that closes idle runs ("yorath-runs")
IDLE_LOCK = 0x796F72_72756E
IDLE_REASON = "closed after the idle time of an external run"


class RunError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def claims(headers: Any) -> dict[str, str]:
    """What the workflow says about the ticket and the initiator: stored, never trusted."""
    out: dict[str, str] = {}
    for name, header in CLAIMED_HEADERS.items():
        value = (headers.get(header) or "").strip()
        if value:
            out[name] = value[:MAX_CLAIM]
    return out


def run_id(headers: Any) -> str | None:
    value = (headers.get(RUN_HEADER) or "").strip()
    if not value:
        return None
    if len(value) > MAX_RUN_ID or not value.isprintable():
        raise RunError(
            400, "bad_run_id", f"{RUN_HEADER} is up to {MAX_RUN_ID} printable characters"
        )
    return value


async def _open(
    session: AsyncSession, deployment: Deployment, correlation: str
) -> Execution | None:
    """The open run of this correlation id in this Deployment, locked for this call."""
    return await session.scalar(
        select(Execution)
        .where(
            Execution.deployment_id == deployment.id,
            Execution.correlation_id == correlation,
            Execution.finished_at.is_(None),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def _new(
    session: AsyncSession,
    deployment: Deployment,
    key: DeploymentKey,
    account_id: uuid.UUID,
    correlation: str | None,
    claimed: dict[str, str],
    source: str | None,
) -> Execution:
    previous = None
    if correlation is not None:
        previous = await session.scalar(
            select(Execution.id)
            .where(
                Execution.deployment_id == deployment.id, Execution.correlation_id == correlation
            )
            .order_by(Execution.created_at.desc())
            .limit(1)
        )
    now = utcnow()
    execution = Execution(
        namespace_id=deployment.namespace_id, deployment_id=deployment.id,
        agent_revision_id=deployment.agent_revision_id, initiated_by_principal_id=account_id,
        effective_principal_id=account_id, trigger=ExecutionTrigger.EXTERNAL,
        status=ExecutionStatus.RUNNING, deployment_key_id=key.id, correlation_id=correlation,
        claimed_context=claimed or None, source_address=source, last_activity_at=now,
        previous_execution_id=previous,
    )  # fmt: skip
    session.add(execution)
    await session.flush()
    session.add(
        ExecutionAttempt(
            execution_id=execution.id, attempt_no=1, status=AttemptStatus.RUNNING, started_at=now
        )
    )
    return execution


async def run_context(
    session: AsyncSession,
    journal: Journal,
    agents_dir: Any,
    *,
    key: DeploymentKey,
    deployment: Deployment,
    correlation: str | None,
    claimed: dict[str, str],
    source: str | None,
) -> tuple[ExecutionContext, bool]:
    """The context of this call: the open run of its correlation id, or a new Execution. Returns
    whether it is new. ``RunError`` when the Deployment does not run now."""
    try:
        agent, revision, card, body, deployment = await load_agent(
            session, (await _agent_name(session, deployment)), agents_dir, deployment.namespace_id
        )
    except GatewayError as exc:
        raise RunError(403, exc.code, str(exc)) from exc
    if not deployment.live:
        raise RunError(
            403, "deployment_not_active",
            f"the Deployment of {agent.name} is {deployment.status.value}: it starts no run",
        )  # fmt: skip
    account = await keys.service_account(session, deployment)
    execution: Execution | None = None
    created = False
    for _ in range(2):  # a parallel first call may create the run a moment before this one
        if correlation is not None:
            execution = await _open(session, deployment, correlation)
        if execution is not None:
            break
        try:
            execution = await _new(
                session, deployment, key, account.id, correlation, claimed, source
            )
            await session.commit()
            created = True
            break
        except IntegrityError:
            await session.rollback()
    if execution is None:
        raise RunError(409, "run_busy", "the run is being created by a parallel call: repeat it")
    if not created:
        changes: dict[str, Any] = {"last_activity_at": utcnow()}
        if claimed:
            changes["claimed_context"] = {**(execution.claimed_context or {}), **claimed}
        await session.execute(update(Execution).where(Execution.id == execution.id).values(changes))
        await session.commit()
        await session.refresh(execution)
    attempt = await session.scalar(
        select(ExecutionAttempt)
        .where(ExecutionAttempt.execution_id == execution.id)
        .order_by(ExecutionAttempt.attempt_no.desc())
        .limit(1)
    )
    assert attempt is not None
    ctx = ExecutionContext(
        execution=execution, attempt=attempt, deployment=deployment, actor=account,
        effective_principal=account, agent=agent, revision=revision, card=card, body=body,
        control_level=ControlLevel.GATEWAY, max_data_class_seen=execution.max_data_class_seen,
        bindings=await bindings_of(session, deployment, card),
        runtime_ceiling=await ceiling_of(session, deployment, card), record_content=False,
    )  # fmt: skip
    if created:
        await journal.audit(
            AuditEventType.EXECUTION_STARTED,
            **ctx.audit_fields(),
            details={
                "deployment_key": f"{key.prefix}…", "run": correlation, "source": source,
                "claimed": claimed or None, "claimed_note": "claimed, not verified",
                "previous_execution_id": (
                    str(execution.previous_execution_id) if execution.previous_execution_id
                    else None
                ),
            },
        )  # fmt: skip
    return ctx, created


async def _agent_name(session: AsyncSession, deployment: Deployment) -> str:
    from yorath.control.model import Agent

    name = await session.scalar(select(Agent.name).where(Agent.id == deployment.agent_id))
    return name or ""


async def touch(session: AsyncSession, ctx: ExecutionContext) -> None:
    """The end of a call counts as activity of its run."""
    await session.execute(
        update(Execution)
        .where(Execution.id == ctx.execution_id, Execution.finished_at.is_(None))
        .values(last_activity_at=utcnow())
    )
    await session.commit()


async def close_idle(session: AsyncSession, journal: Journal, idle_seconds: float) -> int:
    """Closes the external runs without a call for ``idle_seconds`` as ``succeeded``. Only the
    holder of the advisory lock does it; the others return 0 at once."""
    if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": IDLE_LOCK}):
        await session.rollback()
        return 0
    cutoff = utcnow() - timedelta(seconds=idle_seconds)
    rows = (
        await session.scalars(
            select(Execution)
            .where(
                Execution.trigger == ExecutionTrigger.EXTERNAL,
                Execution.finished_at.is_(None),
                Execution.last_activity_at < cutoff,
            )
            .with_for_update(skip_locked=True)
        )
    ).all()
    now = utcnow()
    for execution in rows:
        execution.status, execution.finished_at = ExecutionStatus.SUCCEEDED, now
        await session.execute(
            update(ExecutionAttempt)
            .where(
                ExecutionAttempt.execution_id == execution.id,
                ExecutionAttempt.status == AttemptStatus.RUNNING,
            )
            .values(status=AttemptStatus.SUCCEEDED, finished_at=now)
        )
        journal.stage_audit(
            session, AuditEventType.EXECUTION_FINISHED,
            execution_id=execution.id, namespace_id=execution.namespace_id,
            actor_principal_id=execution.initiated_by_principal_id,
            effective_principal_id=execution.effective_principal_id,
            agent_revision_id=execution.agent_revision_id, control_level=ControlLevel.GATEWAY,
            details={"status": ExecutionStatus.SUCCEEDED.value, "closed": IDLE_REASON},
        )  # fmt: skip
    await session.commit()
    return len(rows)


async def idle_loop(
    sessions: async_sessionmaker[AsyncSession], journal: Journal, idle_seconds: float
) -> None:
    interval = max(1.0, min(60.0, idle_seconds / 4))
    while True:
        try:
            async with sessions() as s:
                await close_idle(s, journal, idle_seconds)
        except Exception:  # noqa: BLE001
            log.exception("closing idle external runs failed")
        await asyncio.sleep(interval)
