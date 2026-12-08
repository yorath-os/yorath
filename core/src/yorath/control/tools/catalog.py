"""Tool catalog: register a provider, refresh its contract, confirm, disable, remove (decision 49).

Every change is the owner's and is staged in the caller's session with its audit event; the
functions that change what a run may call end with ``recheck`` of the Deployments, so an active one
that lost an operation becomes ``degraded`` and comes back when the operation is callable again.

An external MCP server is untrusted: its tool descriptions can carry instructions for a model and
its annotations are hints. A new operation therefore stays ``pending`` (not callable) until the
owner confirms its description and kind of effect; a new description or an incompatible schema
puts it into ``contract_changed`` until the owner confirms again. A built-in operation is
confirmed by the release that ships it.
"""

import asyncio
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from yorath.control.deployments.service import recheck
from yorath.control.journal import AuditEventType, stage_audit
from yorath.control.model import (
    BUILTIN_PROVIDER,
    BUILTIN_PROVIDER_ID,
    BindingKind,
    Connection,
    DeploymentBinding,
    Effect,
    Operation,
    OperationState,
    ProviderKind,
    ToolProvider,
)
from yorath.control.model.tools import PROVIDER_NAME
from yorath.control.tools.contract import compare, contract_version, suggested_effect
from yorath.control.tools.remote import ListedTool, McpHttp, list_inproc, list_remote
from yorath.db import utcnow

log = logging.getLogger(__name__)

# the operations of the built-in provider: effect, and whether the model is offered a tool (the
# GitHub App token of the Developer Agent's sandbox is used by the core, not called by the model)
BUILTIN_OPERATIONS: dict[str, tuple[Effect, bool]] = {
    "search_docs": (Effect.READ, True),
    "read_doc": (Effect.READ, True),
    "query_records": (Effect.READ, True),
    "web_search": (Effect.READ, True),
    "ask_agent": (Effect.READ, True),
    "github": (Effect.WRITE, False),
}


class CatalogError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def ref(provider: ToolProvider, op: Operation) -> str:
    return f"{provider.name}.{op.name}"


# ---- the built-in provider ------------------------------------------------------------------


async def ensure_builtin(session: AsyncSession) -> ToolProvider:
    """The provider ``yorath`` and its operations, as migration 0010 creates them. Commits."""
    provider = await session.get(ToolProvider, BUILTIN_PROVIDER_ID)
    if provider is None:
        provider = ToolProvider(
            id=BUILTIN_PROVIDER_ID, name=BUILTIN_PROVIDER, kind=ProviderKind.BUILTIN,
            requires_connection=False,
        )  # fmt: skip
        session.add(provider)
        await session.flush()
    have = set(
        (
            await session.scalars(
                select(Operation.name).where(Operation.provider_id == provider.id)
            )
        ).all()
    )
    for name, (effect, offered) in BUILTIN_OPERATIONS.items():
        if name not in have:
            session.add(
                Operation(
                    provider_id=provider.id, name=name, effect=effect, offered=offered,
                    state=OperationState.CONFIRMED,
                )
            )  # fmt: skip
    await session.commit()
    return provider


async def sync_builtin(session: AsyncSession, servers: dict[str, Any]) -> None:
    """Descriptions and schemas of the built-in operations from the core's MCP servers (``tools/
    list``): accepted as they are, a changed contract is recorded as ``operation.contract_updated``.
    Commits."""
    provider = await ensure_builtin(session)
    rows = {
        o.name: o
        for o in (
            await session.scalars(select(Operation).where(Operation.provider_id == provider.id))
        ).all()
    }
    for server in servers.values():
        for tool in await list_inproc(server):
            op = rows.get(tool.name)
            if op is None:
                continue
            version = contract_version(tool.input_schema, tool.output_schema)
            if op.contract_version and version != op.contract_version:
                stage_audit(
                    session, AuditEventType.OPERATION_CONTRACT_UPDATED,
                    details={"operation": ref(provider, op), "old_version": op.contract_version,
                             "new_version": version},
                )  # fmt: skip
            _take(op, tool, version)
            op.confirmed_version, op.confirmed_description = version, tool.description
    provider.refreshed_at = utcnow()
    await session.commit()


def _take(op: Operation, tool: ListedTool, version: str) -> None:
    op.description = tool.description
    op.input_schema = tool.input_schema
    op.output_schema = tool.output_schema
    op.annotations = tool.annotations
    op.contract_version = version


# ---- external providers ---------------------------------------------------------------------


def _check_url(url: str) -> None:
    if not re.match(r"^https?://[^\s/]+", url):
        raise CatalogError(422, "bad_url", "the address of an MCP server is an http(s) URL")


async def _fetch(url: str, http_factory: McpHttp) -> Any:
    try:
        return await list_remote(url, http_factory)
    except Exception as exc:  # noqa: BLE001 — any failure of a third-party server is one answer
        log.warning("MCP server %s: %s", url, exc)
        raise CatalogError(
            502, "provider_unreachable", f"the MCP server at {url} did not answer tools/list"
        ) from exc


async def register(
    session: AsyncSession,
    http_factory: McpHttp,
    actor_id: uuid.UUID | None,
    name: str,
    url: str,
    *,
    requires_connection: bool = False,
    config_schema: dict[str, Any] | None = None,
) -> ToolProvider:
    """A new external provider with its operations ``pending``: no Deployment gets anything."""
    if not re.match(PROVIDER_NAME, name) or name == BUILTIN_PROVIDER:
        raise CatalogError(
            422, "bad_name", "a provider name is lower case letters, digits and _ (not yorath)"
        )
    _check_url(url)
    if await session.scalar(select(ToolProvider.id).where(ToolProvider.name == name)):
        raise CatalogError(409, "provider_exists", f"provider {name} is already registered")
    listing = await _fetch(url, http_factory)
    provider = ToolProvider(
        name=name, kind=ProviderKind.EXTERNAL, url=url, server_name=listing.server_name,
        server_version=listing.server_version, requires_connection=requires_connection,
        config_schema=config_schema, created_by=actor_id, refreshed_at=utcnow(),
    )  # fmt: skip
    session.add(provider)
    await session.flush()
    for tool in listing.tools:
        op = Operation(
            provider_id=provider.id, effect=Effect(suggested_effect(tool.annotations)),
            state=OperationState.PENDING, name=tool.name,
        )  # fmt: skip
        _take(op, tool, contract_version(tool.input_schema, tool.output_schema))
        session.add(op)
    stage_audit(
        session, AuditEventType.TOOL_PROVIDER_REGISTERED, actor_principal_id=actor_id,
        details={"provider": name, "url": url, "server_version": listing.server_version,
                 "operations": [t.name for t in listing.tools],
                 "requires_connection": requires_connection},
    )  # fmt: skip
    await session.flush()
    return provider


@dataclass
class RefreshResult:
    added: list[str]
    updated: list[str]  # compatible changes, accepted
    changed: list[str]  # wait for the owner
    removed: list[str]


async def refresh(
    session: AsyncSession, http_factory: McpHttp, provider: ToolProvider, actor_id: uuid.UUID | None
) -> RefreshResult:
    """Compares the operations with ``tools/list`` of the server now. Commits and rechecks."""
    if provider.kind is ProviderKind.BUILTIN:
        raise CatalogError(409, "builtin", "the built-in provider follows the release")
    assert provider.url is not None
    try:
        listing = await list_remote(provider.url, http_factory)
    except Exception as exc:  # noqa: BLE001
        provider.refresh_error = f"tools/list failed: {type(exc).__name__}"[:500]
        await session.commit()
        raise CatalogError(
            502, "provider_unreachable", f"the MCP server of {provider.name} did not answer"
        ) from exc
    rows = {
        o.name: o
        for o in (
            await session.scalars(select(Operation).where(Operation.provider_id == provider.id))
        ).all()
    }
    out = RefreshResult([], [], [], [])
    seen: set[str] = set()
    for tool in listing.tools:
        seen.add(tool.name)
        version = contract_version(tool.input_schema, tool.output_schema)
        op = rows.get(tool.name)
        if op is None:
            op = Operation(
                provider_id=provider.id, effect=Effect(suggested_effect(tool.annotations)),
                state=OperationState.PENDING, name=tool.name,
            )  # fmt: skip
            _take(op, tool, version)
            session.add(op)
            out.added.append(tool.name)
            continue
        if op.state is OperationState.PENDING:
            _take(op, tool, version)  # nothing confirmed yet: the owner sees the newest
            continue
        if version == op.contract_version and tool.description == op.description:
            if op.state is OperationState.REMOVED:
                op.state = OperationState.CONTRACT_CHANGED
                out.changed.append(tool.name)
                _changed(session, provider, op, version, ["the operation is listed again"])
            continue
        if version == op.confirmed_version and tool.description == op.confirmed_description:
            _take(op, tool, version)  # back to what the owner confirmed
            op.state = OperationState.CONFIRMED
            out.updated.append(tool.name)
            continue
        change = compare(op.input_schema, op.output_schema, tool.input_schema, tool.output_schema)
        reasons = list(change.reasons)
        if tool.description != (op.confirmed_description or op.description):
            reasons.append("the description changed")
        if not reasons and op.state is OperationState.CONFIRMED:
            stage_audit(
                session, AuditEventType.OPERATION_CONTRACT_UPDATED, actor_principal_id=actor_id,
                details={"operation": ref(provider, op), "old_version": op.contract_version,
                         "new_version": version},
            )  # fmt: skip
            _take(op, tool, version)
            op.confirmed_version = version
            out.updated.append(tool.name)
            continue
        _changed(session, provider, op, version, reasons or ["the schema changed"])
        _take(op, tool, version)
        op.state = OperationState.CONTRACT_CHANGED
        out.changed.append(tool.name)
    for name, op in rows.items():
        if name not in seen and op.state is not OperationState.REMOVED:
            if op.state is not OperationState.PENDING:
                _changed(session, provider, op, None, ["the server no longer lists it"])
            op.state = OperationState.REMOVED
            out.removed.append(name)
    provider.server_name, provider.server_version = listing.server_name, listing.server_version
    provider.refreshed_at, provider.refresh_error = utcnow(), None
    stage_audit(
        session, AuditEventType.TOOL_PROVIDER_REFRESHED, actor_principal_id=actor_id,
        details={"provider": provider.name, "server_version": listing.server_version,
                 "added": out.added, "updated": out.updated, "changed": out.changed,
                 "removed": out.removed},
    )  # fmt: skip
    await session.commit()
    await recheck(session)
    return out


def _changed(
    session: AsyncSession, provider: ToolProvider, op: Operation, version: str | None,
    reasons: list[str],
) -> None:  # fmt: skip
    stage_audit(
        session, AuditEventType.OPERATION_CONTRACT_CHANGED,
        details={"operation": ref(provider, op), "old_version": op.confirmed_version,
                 "new_version": version, "reasons": reasons},
    )  # fmt: skip


async def confirm(
    session: AsyncSession, op: Operation, actor_id: uuid.UUID | None, effect: Effect
) -> Operation:
    """The owner accepts the description, the schemas and the kind of effect as they are now."""
    provider = await session.get(ToolProvider, op.provider_id)
    assert provider is not None
    if provider.kind is ProviderKind.BUILTIN:
        raise CatalogError(409, "builtin", "a built-in operation is confirmed by the release")
    if op.state is OperationState.REMOVED:
        raise CatalogError(409, "operation_removed", "the server no longer lists the operation")
    op.effect = effect
    op.confirmed_version, op.confirmed_description = op.contract_version, op.description
    op.state = OperationState.CONFIRMED
    stage_audit(
        session, AuditEventType.OPERATION_CONFIRMED, actor_principal_id=actor_id,
        details={"operation": ref(provider, op), "effect": effect.value,
                 "contract_version": op.contract_version, "description": op.description},
    )  # fmt: skip
    await session.commit()
    await recheck(session)
    return op


async def set_operation_enabled(
    session: AsyncSession, op: Operation, actor_id: uuid.UUID | None, enabled: bool
) -> Operation:
    provider = await session.get(ToolProvider, op.provider_id)
    assert provider is not None
    op.enabled = enabled
    stage_audit(
        session,
        AuditEventType.OPERATION_ENABLED if enabled else AuditEventType.OPERATION_DISABLED,
        actor_principal_id=actor_id, details={"operation": ref(provider, op)},
    )  # fmt: skip
    await session.commit()
    await recheck(session)
    return op


async def set_provider_enabled(
    session: AsyncSession, provider: ToolProvider, actor_id: uuid.UUID | None, enabled: bool
) -> ToolProvider:
    provider.enabled = enabled
    stage_audit(
        session,
        AuditEventType.TOOL_PROVIDER_ENABLED if enabled else AuditEventType.TOOL_PROVIDER_DISABLED,
        actor_principal_id=actor_id, details={"provider": provider.name},
    )  # fmt: skip
    await session.commit()
    await recheck(session)
    return provider


async def remove(session: AsyncSession, provider: ToolProvider, actor_id: uuid.UUID | None) -> None:
    """Only a provider nothing uses: an operation bound to a slot or a Connection keeps it (it can
    be disabled instead)."""
    if provider.kind is ProviderKind.BUILTIN:
        raise CatalogError(409, "builtin", "the built-in provider cannot be removed")
    op_ids = select(Operation.id).where(Operation.provider_id == provider.id)
    bound = await session.scalar(
        select(func.count())
        .select_from(DeploymentBinding)
        .where(
            DeploymentBinding.resource_kind == BindingKind.OPERATION,
            DeploymentBinding.resource_id.in_(op_ids),
        )
    )
    connections = await session.scalar(
        select(func.count()).select_from(Connection).where(Connection.provider_id == provider.id)
    )
    if bound or connections:
        raise CatalogError(
            409, "provider_in_use",
            f"provider {provider.name} has {bound} slot binding(s) and {connections} "
            "connection(s): disable it instead",
        )  # fmt: skip
    stage_audit(
        session, AuditEventType.TOOL_PROVIDER_REMOVED, actor_principal_id=actor_id,
        details={"provider": provider.name, "url": provider.url},
    )  # fmt: skip
    await session.delete(provider)
    await session.commit()


async def refresh_all(session: AsyncSession, http_factory: McpHttp) -> None:
    """The scheduled check of every enabled external provider; a server that does not answer keeps
    its operations as they were."""
    providers = (
        await session.scalars(
            select(ToolProvider).where(
                ToolProvider.kind == ProviderKind.EXTERNAL, ToolProvider.enabled.is_(True)
            )
        )
    ).all()
    for provider in providers:
        try:
            await refresh(session, http_factory, provider, None)
        except CatalogError as exc:
            log.warning("refresh of %s: %s", provider.name, exc)


async def refresh_loop(
    sessions: async_sessionmaker[AsyncSession], http: Callable[[], McpHttp], seconds: float
) -> None:
    """The scheduled contract check (``gateway.tool_refresh_seconds``)."""
    while True:
        await asyncio.sleep(seconds)
        try:
            async with sessions() as session:
                await refresh_all(session, http())
        except Exception:  # noqa: BLE001 — the next round tries again
            log.exception("scheduled refresh of the tool catalog failed")
