"""ToolGateway is the tool PEP: slot → catalog operation → Connection → PDP ``use_tool`` → MCP.

The agent is offered only the tools its bound slots give (decision 48), each with a ``slot``
argument: the names of the bound slots that offer it, optional when there is one. Every call goes
through the same checks in this order (decision 49), each one before the PDP and before the server:

1. the slot is bound and offers the tool (``slot_not_bound``, ``slot_required``), and its header
   declares the operation (``operation_not_in_slot``);
2. the provider and the operation are enabled and confirmed (``operation_disabled``), the contract
   is the confirmed one (``contract_changed``);
3. the Connection of the slot is in the Namespace of the run and enabled (``connection_disabled``)
   and allows the operation (``operation_not_allowed``); a provider that needs one has one
   (``connection_required``);
4. the PDP ``use_tool`` with the operation and its kind of effect.

The catalog and the Connection are read from the database on every call, so disabling one stops
the next call. The Connection reaches a built-in server as an object in this process and an
external one as headers of the MCP request; it is never an argument the model fills in, and its
secret is not in the trace, the audit or the result (a server that echoes it gets it redacted).
"""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit

from mcp import Client
from mcp.types import RequestParamsMeta
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.deployments.bindings import Bindings, BoundOperation
from yorath.control.journal import AuditEventType, Decision, Journal, SpanKind, SpanStatus
from yorath.control.journal.events import tool_attributes
from yorath.control.model import (
    Connection,
    DataClass,
    Execution,
    Operation,
    OperationState,
    ProviderKind,
    ToolProvider,
)
from yorath.control.tools.remote import ConnectionHandle, McpHttp, default_http, remote_client
from yorath.enforcement import entities as E
from yorath.enforcement.authorize import enforce
from yorath.enforcement.gateway.context import ExecutionContext
from yorath.enforcement.gateway.errors import GatewayDenied
from yorath.enforcement.namespaces import NotFound, ResourceKind, resolve
from yorath.enforcement.pdp import AuthzRequest, EntityRef, PolicyDecisionPoint
from yorath.enforcement.secrets import SecretStore, SecretStoreUnavailable
from yorath.runtime.tools import ToolRegistry, ToolResult
from yorath.runtime.tools.registry import EXECUTION_META, IDEMPOTENCY_META, SLOT_META

SLOT_ARG = "slot"
USE = "use"

log = logging.getLogger(__name__)


def principal_entity(ctx: ExecutionContext) -> dict[str, Any]:
    from yorath.control.model import ServiceAccount, User

    p = ctx.effective_principal
    if isinstance(p, User):
        return E.user_entity(p, ctx.principal_roles)
    if isinstance(p, ServiceAccount):
        return E.service_account_entity(p, ctx.agent.name)
    raise TypeError(f"unknown principal kind {p.kind}")


@dataclass(frozen=True)
class Described:
    """A tool a slot gives, as a caller sees it: name, description, MCP input schema, the
    catalog operation behind it."""

    name: str
    description: str
    input_schema: dict[str, Any]
    bound: BoundOperation
    operation: Operation


@dataclass
class Prepared:
    """A call that passed the catalog and Connection checks."""

    slot: str
    bound: BoundOperation
    operation: Operation
    provider: ToolProvider
    connection: Connection | None = None
    handle: ConnectionHandle | None = None

    def details(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "operation": self.bound.ref,
            "effect": self.operation.effect.value,
            "connection": self.connection.name if self.connection else None,
        }


def _deny(code: str, reason: str, name: str) -> GatewayDenied:
    return GatewayDenied(code, reason, action="use_tool", resource=name)


class ToolGateway:
    def __init__(
        self,
        registry: ToolRegistry,
        pdp: PolicyDecisionPoint,
        journal: Journal,
        *,
        sessions: Callable[[], AsyncSession],
        secrets: SecretStore,
        mcp_http: Callable[[], McpHttp] = lambda: default_http,
        timeout_seconds: float = 60.0,
    ) -> None:
        self._registry = registry
        self._pdp = pdp
        self._journal = journal
        self._sessions = sessions
        self._secrets = secrets
        self._mcp_http = mcp_http  # read on every call: tests put a third-party server here
        self._timeout = timeout_seconds

    # ---- what the model is offered ---------------------------------------------------------

    async def _catalog(
        self, session: AsyncSession, ops: list[BoundOperation]
    ) -> dict[str, tuple[Operation, ToolProvider]]:
        if not ops:
            return {}
        providers = {o.provider for o in ops}
        rows = await session.execute(
            select(Operation, ToolProvider)
            .join(ToolProvider, ToolProvider.id == Operation.provider_id)
            .where(ToolProvider.name.in_(providers), Operation.name.in_({o.name for o in ops}))
            .execution_options(populate_existing=True)
        )
        return {f"{p.name}.{o.name}": (o, p) for o, p in rows.all()}

    async def describe(self, bindings: Bindings) -> tuple[dict[str, Described], list[str]]:
        """The tools the bound slots give, each with its description, MCP input schema (without
        the ``slot`` of the Gateway) and catalog operation, and the names that cannot be called
        now (disabled, not confirmed, without their server). A built-in operation is described by
        its MCP server's ``tools/list``, an external one by the contract the owner confirmed."""
        offered: dict[str, BoundOperation] = {}
        for slot in bindings.slots.values():
            for op in slot.offered():
                offered.setdefault(op.tool, op)
        async with self._sessions() as session:
            catalog = await self._catalog(session, list(offered.values()))
        out: dict[str, Described] = {}
        missing: list[str] = []
        for name, op in offered.items():
            row = catalog.get(op.ref)
            if row is None or not _callable(*row):
                missing.append(name)
                continue
            operation, provider = row
            if provider.kind is ProviderKind.BUILTIN:
                described = await self._builtin_description(name)
                if described is None:
                    missing.append(name)
                    continue
                description, schema = described
            else:
                description, schema = operation.description, dict(operation.input_schema)
            schema.pop("title", None)
            out[name] = Described(name, description, schema, op, operation)
        return out, missing

    async def list_tools(self, ctx: ExecutionContext) -> list[dict[str, Any]]:
        """Tools of the bound slots, in the OpenAI ``tools`` shape, with the ``slot`` argument of
        the Gateway. One that cannot be called now is left out and remembered in the context."""
        described, missing = await self.describe(ctx.bindings)
        out = [
            {
                "type": "function",
                "function": {
                    "name": d.name,
                    "description": d.description,
                    "parameters": with_slot(d.input_schema, ctx.bindings.slots_for(d.name)),
                },
            }
            for d in described.values()
        ]
        if missing:
            ctx.unavailable_tools = sorted(set(ctx.unavailable_tools) | set(missing))
        return out

    async def _builtin_description(self, name: str) -> tuple[str, dict[str, Any]] | None:
        server = self._registry.get(name)
        if server is None:
            return None
        async with Client(server) as client:
            listed = await client.list_tools()
        for tool in listed.tools:
            if tool.name == name:
                return " ".join((tool.description or "").split()), dict(tool.input_schema)
        return None

    # ---- the checks of one call ------------------------------------------------------------

    def resolve_slot(self, ctx: ExecutionContext, name: str, requested: Any) -> str:
        """The bound slot of the call; ``GatewayDenied`` when the slot is not bound, the call does
        not say which of several, or the slot binds the operation without declaring it."""
        slots = ctx.bindings.slots_for(name)
        if not slots:
            holders = [s.name for s in ctx.bindings.slots.values() if s.operation(name)]
            if holders and (requested in (None, "") or requested in holders):
                slot = requested if requested in holders else holders[0]
                raise _deny(
                    "operation_not_in_slot",
                    f"slot {slot} binds {name}, but the agent revision does not declare it",
                    name,
                )
        if requested in (None, "") and len(slots) == 1:
            return slots[0]
        if requested in (None, "") and slots:
            raise _deny("slot_required", f"say which slot: {', '.join(slots)}", name)
        if not isinstance(requested, str) or requested not in slots:
            shown = requested if isinstance(requested, str) else "none"
            raise _deny(
                "slot_not_bound", f"slot {shown} is not bound to {name} in this Deployment", name
            )
        return requested

    async def _prepare(
        self, ctx: ExecutionContext, session: AsyncSession, slot: str, name: str
    ) -> Prepared:
        bound_slot = ctx.bindings.slot(slot)
        assert bound_slot is not None
        bound = bound_slot.operation(name)
        assert bound is not None  # resolve_slot found the slot through it
        row = (await self._catalog(session, [bound])).get(bound.ref)
        if row is None:
            raise _deny("operation_disabled", f"operation {bound.ref} is not in the catalog", name)
        operation, provider = row
        if not provider.enabled:
            raise _deny("operation_disabled", f"provider {provider.name} is disabled", name)
        if not operation.enabled or operation.state in (
            OperationState.PENDING, OperationState.REMOVED,
        ):  # fmt: skip
            state = "disabled" if not operation.enabled else operation.state.value
            raise _deny("operation_disabled", f"operation {bound.ref} is {state}", name)
        if operation.state is OperationState.CONTRACT_CHANGED:
            raise _deny(
                "contract_changed",
                f"the contract of {bound.ref} changed and waits for the owner to confirm it",
                name,
            )
        prepared = Prepared(slot, bound, operation, provider)
        link = bound_slot.connection
        if link is None:
            if provider.requires_connection:
                raise _deny(
                    "connection_required", f"slot {slot} has no connection of {provider.name}", name
                )
            return prepared
        try:
            connection: Connection = await resolve(
                session, self._journal, ctx, ResourceKind.CONNECTION, link.id, USE
            )
        except NotFound:
            raise _deny(
                "connection_disabled", "the connection of the slot is not in this Namespace", name
            ) from None
        await session.refresh(connection)  # a change made a moment ago in another session
        prepared.connection = connection
        if not connection.enabled:
            raise _deny("connection_disabled", f"connection {connection.name} is disabled", name)
        if connection.provider_id != provider.id or operation.name not in (
            connection.allowed_operations
        ):
            raise _deny(
                "operation_not_allowed",
                f"connection {connection.name} does not allow {operation.name}",
                name,
            )
        ceiling = ctx.runtime_ceiling
        if ceiling is not None and connection.data_class.rank > ceiling.rank:
            raise _deny(
                "runtime_class_exceeded",
                f"connection {connection.name} returns {connection.data_class.value}, runtime "
                f"{ctx.card.runtime} may receive up to {ceiling.value}",
                name,
            )
        secret = None
        if connection.secret_ref:
            try:
                secret = await self._secrets.get(connection.secret_ref)
            except SecretStoreUnavailable:
                raise _deny(
                    "connection_disabled",
                    f"the secret of connection {connection.name} is unavailable",
                    name,
                ) from None
        prepared.handle = ConnectionHandle(connection.name, dict(connection.config), secret)
        return prepared

    async def _denied(
        self, ctx: ExecutionContext, name: str, exc: GatewayDenied, details: dict[str, Any]
    ) -> ToolResult:
        """A call refused before the PDP and the server: the reason, the operation and the
        Connection go to the audit, never the arguments or a secret."""
        await self._journal.audit(
            AuditEventType.POLICY_DENIED,
            **ctx.audit_fields(),
            tool=name,
            data_class=ctx.context_class,
            decision=Decision.DENY,
            reason=exc.reason,
            details={"code": exc.code, **details},
        )
        return ToolResult(
            content=f"Tool {name} is denied: {exc.reason}.",
            is_error=True,
            meta={"denied": True, "code": exc.code, "reasons": [exc.code]},
        )

    # ---- the call --------------------------------------------------------------------------

    async def call_tool(
        self,
        ctx: ExecutionContext,
        session: AsyncSession,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        meta: dict[str, Any] | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Checks → PDP → MCP → class label → span and audit. A denial or an error reaches the
        model as a result. ``attributes`` go to the span (the caller of an external workflow:
        its source address and idempotency key)."""
        arguments = dict(arguments or {})
        audit = ctx.audit_fields()
        requested = arguments.pop(SLOT_ARG, None)
        details: dict[str, Any] = {}
        try:
            slot = self.resolve_slot(ctx, name, requested)
            details["slot"] = slot
            bound = ctx.bindings.slot(slot).operation(name)  # type: ignore[union-attr]
            details["operation"] = bound.ref if bound else None
            prepared = await self._prepare(ctx, session, slot, name)
        except GatewayDenied as exc:
            link = ctx.bindings.slot(details["slot"]).connection if "slot" in details else None  # type: ignore[union-attr]
            if link is not None:
                details["connection"] = link.name
            return await self._denied(ctx, name, exc, details)
        builtin = prepared.provider.kind is ProviderKind.BUILTIN
        server = self._registry.get(name) if builtin else None
        if builtin and server is None:  # not a policy decision: the tool is just absent
            return ToolResult(content=f"Tool {name} is unavailable.", is_error=True)
        max_class = self._registry.max_class(name) if builtin else DataClass.RESTRICTED
        decision = await enforce(
            self._pdp,
            self._journal,
            AuthzRequest.build(
                E.principal_ref(ctx.effective_principal),
                "use_tool",
                EntityRef(type="Tool", id=name),
                namespace_id=ctx.namespace_id,
                agent=ctx.agent.name,
                context_class=ctx.context_class.rank,
            ),
            [
                principal_entity(ctx),
                E.agent_entity(ctx.agent, ctx.bindings),
                E.tool_entity(
                    name,
                    max_class,
                    effect=prepared.operation.effect.value,
                    operation=prepared.bound.ref,
                    provider=prepared.provider.name,
                ),
            ],  # fmt: skip
            tool=name,
            data_class=ctx.context_class,
            **audit,
        )
        if not decision.allowed:
            return ToolResult(
                content=f"Tool {name} is denied by policy: {decision.reason_text}.",
                is_error=True,
                meta={"denied": True, "reasons": decision.reasons},
            )
        recorded = arguments
        if prepared.handle is not None and prepared.handle.secret:
            # the trace keeps the arguments; never the secret of the Connection
            recorded = json.loads(prepared.handle.redact(json.dumps(arguments, ensure_ascii=False)))
        attributes = tool_attributes(
            name,
            **{
                "yorath.tool.arguments": recorded,
                "yorath.slot": prepared.slot,
                "yorath.operation": prepared.bound.ref,
                "yorath.operation.effect": prepared.operation.effect.value,
                "yorath.connection": prepared.connection.name if prepared.connection else None,
                **(attributes or {}),
            },
        )
        async with self._journal.span(
            ctx.execution_id,
            name,
            SpanKind.TOOL,
            namespace_id=ctx.namespace_id,
            attempt_id=ctx.attempt.id,
            agent_id=ctx.agent.id,
            parent_span_id=ctx.root_span_id,
            attributes=attributes,
        ) as span:
            if builtin:
                result = await self._invoke_builtin(
                    server,
                    name,
                    arguments,
                    ctx,
                    prepared,
                    {**(meta or {}), SLOT_META: prepared.slot},
                )
            else:
                result = await self._invoke_external(name, arguments, ctx, prepared, meta)
            if prepared.handle is not None:
                result = _redacted(result, prepared.handle)
            if prepared.connection is not None and not result.is_error:
                # what comes through a Connection has the class its admin gave it: the server
                # cannot lower it (decision 50)
                result = result.model_copy(
                    update={
                        "data_class": _higher(result.data_class, prepared.connection.data_class)
                    }
                )
            if ctx.runtime_ceiling is not None:
                result = await self._within_ceiling(ctx, name, result, prepared)
            raised = ctx.raise_class(result.data_class)
            span.attributes.update(
                {
                    "yorath.tool.is_error": result.is_error,
                    "yorath.tool.data_class": result.data_class.value
                    if result.data_class
                    else None,
                    "yorath.assets.allowed": result.assets_allowed,
                    "yorath.assets.denied": result.assets_denied,
                    "yorath.hits": result.meta.get("hits"),
                    "yorath.max_data_class": ctx.context_class.value,
                    "yorath.documents": [c.document_id for c in result.citations],
                    "yorath.result.ids": _ids(result.meta.get("structured")),
                    "yorath.result.code": result.meta.get("code"),
                    "yorath.result.outcome": result.meta.get("outcome"),
                    "yorath.withheld": (result.meta.get("withheld") or {}).get("count"),
                }
            )
            if result.is_error:
                span.status = SpanStatus.ERROR  # Journal keeps an error set in advance
        if raised:
            ctx.execution.max_data_class_seen = ctx.max_data_class_seen
            execution = await session.get(Execution, ctx.execution_id)
            if execution is not None:
                execution.max_data_class_seen = ctx.max_data_class_seen
                await session.commit()
        await self._journal.audit(
            AuditEventType.TOOL_CALLED,
            **audit,
            tool=name,
            data_class=result.data_class,
            decision=Decision.PERMIT,
            reason=decision.reason_text,
            details={
                **prepared.details(),
                "is_error": result.is_error,
                "code": result.meta.get("code"),
                "hits": result.meta.get("hits"),
                "assets_allowed": result.assets_allowed,
                "assets_denied": result.assets_denied,
            },
        )
        return result

    async def _invoke_builtin(
        self,
        server: Any,
        name: str,
        arguments: dict[str, Any],
        ctx: ExecutionContext,
        prepared: Prepared,
        meta: dict[str, Any] | None,
    ) -> ToolResult:
        request_meta = {EXECUTION_META: str(ctx.execution_id), **(meta or {})}
        timeout = self._registry.timeout(name) or self._timeout
        if prepared.handle is not None:
            ctx.call_connections[prepared.slot] = prepared.handle
        try:
            async with asyncio.timeout(timeout), Client(server) as client:
                raw = await client.call_tool(
                    name, arguments, meta=cast(RequestParamsMeta, request_meta)
                )
        except TimeoutError:
            return ToolResult(
                content=f"Tool {name} did not answer within {timeout:.0f} s.",
                is_error=True,
                meta={"code": "tool_timeout", "outcome": "unknown"},
            )
        except Exception as exc:  # noqa: BLE001 — a tool error does not bring down the Execution
            log.exception("tool %s failed", name)
            return ToolResult(content=f"Tool {name} error: {exc}", is_error=True)
        finally:
            ctx.call_connections.pop(prepared.slot, None)
        if raw.structured_content:
            try:
                return ToolResult.model_validate(raw.structured_content)
            except Exception:  # noqa: BLE001 — a server without our result shape
                pass
        return _plain(raw, name)

    async def _within_ceiling(
        self, ctx: ExecutionContext, name: str, result: ToolResult, prepared: Prepared
    ) -> ToolResult:
        """A result above the ceiling of an external runtime does not leave: the built-in data
        tools withhold single passages themselves, this is the guard for anything else."""
        ceiling = ctx.runtime_ceiling
        cls = result.data_class
        if ceiling is None or cls is None or cls.rank <= ceiling.rank:
            return result
        withheld = max(len(result.citations), 1)
        await self._journal.audit(
            AuditEventType.POLICY_DENIED,
            **ctx.audit_fields(),
            tool=name,
            data_class=cls,
            decision=Decision.DENY,
            reason=f"class {cls.value} is above the ceiling {ceiling.value} of {ctx.card.runtime}",
            details={"code": "runtime_class_exceeded", **prepared.details(),
                     "withheld": withheld, "runtime": ctx.card.runtime},
        )  # fmt: skip
        return ToolResult(
            content=f"Tool {name}: the result is withheld: runtime_class_exceeded.",
            is_error=True,
            meta={
                "denied": True, "code": "runtime_class_exceeded",
                "withheld": {"count": withheld, "reason": "runtime_class_exceeded"},
            },
        )  # fmt: skip

    async def _invoke_external(
        self,
        name: str,
        arguments: dict[str, Any],
        ctx: ExecutionContext,
        prepared: Prepared,
        meta: dict[str, Any] | None = None,
    ) -> ToolResult:
        """An external MCP server over Streamable HTTP. Its answer is text for the model: it
        cannot set a class, citations or a denial of its own. Only the idempotency key of the
        call goes along in the request ``_meta`` (decision 50); the Execution id does not."""
        url = prepared.provider.url or ""
        await self._journal.audit(
            AuditEventType.EGRESS_ALLOWED,
            **ctx.audit_fields(),
            tool=name,
            decision=Decision.PERMIT,
            details={"domain": urlsplit(url).hostname, "operation": prepared.bound.ref},
        )
        headers = prepared.handle.headers() if prepared.handle else None
        sent = {k: v for k, v in (meta or {}).items() if k == IDEMPOTENCY_META} or None
        try:
            async with (
                asyncio.timeout(self._timeout),
                self._mcp_http()(headers) as http,
                remote_client(url, http) as client,
            ):
                raw = await client.call_tool(
                    prepared.operation.name, arguments, meta=cast(RequestParamsMeta, sent)
                )
        except TimeoutError:
            return ToolResult(
                content=f"Tool {name} did not answer within {self._timeout:.0f} s.",
                is_error=True,
                meta={"code": "tool_timeout", "outcome": "unknown"},
            )
        except Exception as exc:  # noqa: BLE001 — a server that is down is an error result
            log.warning("tool %s at %s failed: %s", name, url, type(exc).__name__)
            # a refused connection reached nothing; any other break may have reached the server
            unreached = _unreached(exc)
            return ToolResult(
                content=f"Tool {name} error: the server did not answer ({type(exc).__name__})",
                is_error=True,
                meta={"code": "tool_unreachable", "outcome": "none" if unreached else "unknown"},
            )
        return _external(raw, name)


def _callable(operation: Operation, provider: ToolProvider) -> bool:
    return provider.enabled and operation.enabled and operation.state is OperationState.CONFIRMED


def _plain(raw: Any, name: str) -> ToolResult:
    text = "\n".join(getattr(c, "text", "") for c in raw.content if hasattr(c, "text"))
    if raw.is_error:
        return ToolResult(content=text or f"Tool {name} error.", is_error=True)
    return ToolResult(content=text or json.dumps(raw.structured_content, ensure_ascii=False))


# an error code an external server may name in ``structuredContent.code`` of an error result;
# anything else is just an error of the tool
EXTERNAL_ERROR_CODES = frozenset({"not_found", "invalid_arguments", "conflict"})


def _external(raw: Any, name: str) -> ToolResult:
    """The answer of an external server: text, its structured content as data only (never a
    class or citations), and on an error the code it names, when it is one of a few known ones."""
    result = _plain(raw, name)
    structured = raw.structured_content if isinstance(raw.structured_content, dict) else None
    meta: dict[str, Any] = {}
    if structured is not None:
        meta["structured"] = structured
    if raw.is_error:
        code = structured.get("code") if structured else None
        meta["code"] = code if code in EXTERNAL_ERROR_CODES else "tool_error"
    return result.model_copy(update={"meta": meta}) if meta else result


def _unreached(exc: BaseException) -> bool:
    """Was the request never delivered: a refused or failed connection, nothing else."""
    import httpx2

    seen: list[BaseException] = [exc]
    while seen:
        current = seen.pop()
        if isinstance(current, (httpx2.ConnectError, ConnectionRefusedError)):
            return True
        if isinstance(current, BaseExceptionGroup):
            seen.extend(current.exceptions)
        if current.__cause__ is not None:
            seen.append(current.__cause__)
    return False


def _ids(structured: Any) -> dict[str, Any]:
    """The identifiers of a structured result (``article_id``, ``ticket_id``): what the trace keeps
    of it, never its text."""
    if not isinstance(structured, dict):
        return {}
    return {
        k: v for k, v in structured.items()
        if k.endswith("_id") and isinstance(v, (int, str)) and len(str(v)) <= 100
    }  # fmt: skip


def _higher(a: DataClass | None, b: DataClass) -> DataClass:
    return b if a is None or b.rank > a.rank else a


def _redacted(result: ToolResult, handle: ConnectionHandle) -> ToolResult:
    """No secret of the Connection in what the model, the trace and the audit get."""
    if not handle.secret:
        return result
    return result.model_copy(
        update={
            "content": handle.redact(result.content),
            "meta": json.loads(handle.redact(json.dumps(result.meta, ensure_ascii=False))),
        }
    )


def with_slot(schema: dict[str, Any], slots: list[str]) -> dict[str, Any]:
    """The tool's MCP schema plus ``slot``: the bound slots that offer it, required when there
    are several."""
    properties = dict(schema.get("properties") or {})
    properties[SLOT_ARG] = {
        "type": "string",
        "enum": slots,
        "description": "Which slot of the agent to use: " + ", ".join(slots),
    }
    required = [r for r in schema.get("required") or [] if r != SLOT_ARG]
    if len(slots) > 1:
        required.append(SLOT_ARG)
    out = {**schema, "properties": properties}
    if required:
        out["required"] = required
    else:
        out.pop("required", None)
    return out
