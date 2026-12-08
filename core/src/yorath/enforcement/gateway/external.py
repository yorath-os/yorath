"""The operations API for a workflow outside Yorath (decision 50): ``/api/v1/slots``.

A Dify HTTP Request node and a Python script call the same thing::

    POST /api/v1/slots/{slot}/{operation}
    Authorization: Bearer yrd_…
    X-Yorath-Run: <up to 128 characters, optional>
    Idempotency-Key: <required for write and send>
    X-Yorath-Claimed-Subject / X-Yorath-Claimed-Thread: <optional, never trusted>
    { …the arguments of the operation… }

The key names the Deployment; the Namespace, the bindings and the service account follow from it.
Nothing in the request picks them: a query parameter, the ``X-Yorath-Namespace`` header or a body
field such as ``namespace``, ``deployment``, ``connection`` or ``asset`` is refused (422
``unexpected_scope``) and written to the audit of the key's Namespace. The call goes through the
same ``ToolGateway.call_tool`` as the agent loop: the same checks, PDP, class labels and audit, so
the same arguments give the same answer and the same refusal to any client. A refusal is RFC 9457
``application/problem+json`` with the code the loop gets (``slot_not_bound``, ``not_found``,
``runtime_class_exceeded``, …). ``GET /api/v1/slots`` describes the slots, operations and schemas,
so a workflow is set up without the panel.

The model is the OpenAI-compatible ``/v1`` with the same key (``public.py``).
"""

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import jsonschema
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import SlotKind
from yorath.control.deployments import keys
from yorath.control.deployments.bindings import OPERATION_TOOLS, Bindings, BoundSlot
from yorath.control.deployments.external import connection_classes, higher, model_context_class
from yorath.control.deployments.service import bindings_of, card_of
from yorath.control.identity.deps import Db
from yorath.control.journal import AuditEventType, Decision, SpanKind
from yorath.control.model import (
    AgentRevision,
    Deployment,
    DeploymentKey,
    Effect,
    ExecutionStatus,
    IdempotencyState,
    Operation,
    ToolProvider,
)
from yorath.enforcement.gateway import boundary, idempotency
from yorath.enforcement.gateway.context import ExecutionContext, finish
from yorath.enforcement.gateway.runs import RunError, claims, run_context, run_id, touch
from yorath.enforcement.gateway.tools import Described
from yorath.runtime.tools import ToolResult
from yorath.runtime.tools.registry import IDEMPOTENCY_META

router = APIRouter(prefix="/api/v1", tags=["deployment-api"])

PROBLEM = "application/problem+json"
# names a caller might use to pick a scope of its own: no operation has such an argument
SCOPE_FIELDS = frozenset(
    {
        "namespace", "namespace_id", "deployment", "deployment_id", "connection",
        "connection_id", "asset", "asset_id", "source", "source_id", "slot", "agent", "tenant",
    }
)  # fmt: skip
SCOPE_HEADERS = ("x-yorath-namespace",)
# refusals before the server and the PDP, and what they are in HTTP
DENIED = {
    "slot_not_bound": 403, "slot_required": 403, "operation_not_in_slot": 403,
    "operation_disabled": 403, "contract_changed": 403, "connection_disabled": 403,
    "operation_not_allowed": 403, "connection_required": 403, "runtime_class_exceeded": 403,
}  # fmt: skip
TOOL_ERRORS = {"tool_timeout": 504, "tool_unreachable": 502, "invalid_arguments": 422,
               "conflict": 409}  # fmt: skip


def problem(status: int, code: str, detail: str, **extra: Any) -> JSONResponse:
    """RFC 9457: ``type`` is ``about:blank``, the machine code is the ``code`` member."""
    body = {
        "type": "about:blank",
        "title": HTTPStatus(status).phrase,
        "status": status,
        "code": code,
        "detail": detail,
        **{k: v for k, v in extra.items() if v is not None},
    }
    return JSONResponse(body, status, media_type=PROBLEM)


class Refused(Exception):
    def __init__(self, response: JSONResponse) -> None:
        self.response = response


def source_address(request: Request) -> str | None:
    return request.client.host if request.client else None


async def caller(request: Request, db: AsyncSession) -> tuple[DeploymentKey, Deployment]:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    found = (
        await keys.resolve_key(db, token.strip(), source_address(request))
        if scheme.lower() == "bearer"
        else None
    )
    if found is None:
        raise Refused(problem(401, "invalid_deployment_key", "a live Deployment key is required"))
    key, deployment = found
    code = await boundary.refusal(
        request, db, deployment.namespace_id,
        deployment_key=f"{key.prefix}…", deployment_id=str(deployment.id),
    )  # fmt: skip
    if code is not None:
        raise Refused(problem(403, code, boundary.DETAILS[code]))
    return found


async def _card_and_bindings(db: AsyncSession, deployment: Deployment):
    revision = await db.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    card = card_of(revision)
    return revision, card, await bindings_of(db, deployment, card)


def operation_url(slot: str, operation: str) -> str:
    return f"/api/v1/slots/{slot}/{operation}"


def _slot_operations(slot: BoundSlot) -> list[tuple[str, str]]:
    """(name in the URL, tool name) of what a bound slot offers: a data slot by its operations
    (``search``, ``read``, ``query``), a tool or channel slot by the operation names."""
    if slot.spec.kind is SlotKind.DATA:
        return [(o, OPERATION_TOOLS[o]) for o in slot.spec.operations] if slot.assets else []
    return [(o.name, o.tool) for o in slot.offered()]


def tool_for(bindings: Bindings, slot: str, operation: str) -> str:
    """The Gateway tool behind ``/{slot}/{operation}``; an unknown pair is passed on as is, and the
    Gateway refuses it with its own code and audit."""
    bound = bindings.slot(slot)
    if bound is not None:
        for name, tool in _slot_operations(bound):
            if name == operation:
                return tool
    return operation


async def _effect(db: AsyncSession, described: Described | None) -> Operation | None:
    if described is None:
        return None
    return await db.scalar(
        select(Operation)
        .join(ToolProvider, ToolProvider.id == Operation.provider_id)
        .where(
            ToolProvider.name == described.bound.provider, Operation.name == described.bound.name
        )
    )


@router.get("/slots")
async def list_slots(request: Request, db: Db):
    """The slots of the key's Deployment with their operations, schemas and models."""
    try:
        key, deployment = await caller(request, db)
    except Refused as exc:
        return exc.response
    revision, card, bindings = await _card_and_bindings(db, deployment)
    described, _ = await request.app.state.tool_gateway.describe(bindings)
    effects = {
        d.name: d.operation.effect.value for d in described.values()
    }  # the catalog row behind each tool
    slots = []
    for name, spec in card.requires.items():
        bound = bindings.slot(name)
        entry: dict[str, Any] = {
            "name": name, "kind": spec.kind.value, "optional": spec.optional,
            "bound": bool(bound and bound.bound), "operations": [],
        }  # fmt: skip
        if spec.kind is SlotKind.MODEL:
            entry["models"] = list(bound.models) if bound else []
            entry["endpoint"] = "/v1/chat/completions"
        for op, tool in _slot_operations(bound) if bound else []:
            d = described.get(tool)
            if d is None:
                continue
            effect = effects[tool]
            entry["operations"].append(
                {
                    "name": op, "url": operation_url(name, op), "effect": effect,
                    "idempotency_key": "required" if effect in ("write", "send") else "not_used",
                    "description": d.description, "input_schema": d.input_schema,
                }
            )  # fmt: skip
        slots.append(entry)
    return {
        "agent": card.name, "revision": revision.revision_no, "runtime": card.runtime,
        "data_class": (await _ceiling(db, deployment, card)),
        "slots": slots,
    }  # fmt: skip


async def _ceiling(db: AsyncSession, deployment: Deployment, card: Any) -> str | None:
    from yorath.control.deployments.external import ceiling_of

    found = await ceiling_of(db, deployment, card)
    return found.value if found else None


async def _scope_refusal(
    request: Request, deployment: Deployment, slot: str, operation: str, fields: list[str]
) -> JSONResponse:
    await request.app.state.journal.audit(
        AuditEventType.REQUEST_UNEXPECTED_SCOPE,
        namespace_id=deployment.namespace_id,
        agent_id=deployment.agent_id,
        decision=Decision.DENY,
        reason="a call may not choose its Namespace, Deployment, connection or source",
        details={
            "slot": slot, "operation": operation, "fields": fields,
            "deployment_id": str(deployment.id), "source": source_address(request),
        },
    )  # fmt: skip
    return problem(
        422, "unexpected_scope",
        f"the key decides the scope of a call; remove {', '.join(fields)}",
    )  # fmt: skip


def _check_arguments(arguments: dict[str, Any], described: Described) -> str | None:
    """The arguments fit the operation's input schema: nothing unknown, the rest valid."""
    known = set((described.input_schema.get("properties") or {}).keys())
    extra = sorted(set(arguments) - known)
    if extra:
        return f"unknown argument {', '.join(extra)}"
    try:
        jsonschema.validate(arguments, described.input_schema)
    except jsonschema.ValidationError as exc:
        return exc.message
    return None


def _body(result: ToolResult, ctx: ExecutionContext) -> tuple[int, dict[str, Any]]:
    """The answer of a call, the same for any client: a result or an RFC 9457 problem."""
    meta = result.meta
    withheld = meta.get("withheld")
    if not result.is_error:
        out: dict[str, Any] = {"content": result.content}
        if result.citations:
            out["citations"] = [c.model_dump(exclude_none=True) for c in result.citations]
        if "structured" in meta:
            out["structured"] = meta["structured"]
        if withheld:
            out["withheld"] = withheld
        return 200, {
            "result": out,
            "data_class": result.data_class.value if result.data_class else None,
            "execution_id": str(ctx.execution_id),
            "replayed": False,
        }
    code = meta.get("code")
    if meta.get("not_found") or code == "not_found":
        status, code = 404, "not_found"
    elif code in DENIED:
        status = DENIED[code]
    elif meta.get("denied"):
        status, code = 403, "policy_denied"
    else:
        status = TOOL_ERRORS.get(code or "", 502)
        code = code or "tool_error"
    body = {
        "type": "about:blank", "title": HTTPStatus(status).phrase, "status": status,
        "code": code, "detail": result.content, "execution_id": str(ctx.execution_id),
    }  # fmt: skip
    if withheld:
        body["withheld"] = withheld
    return status, body


def _status(result: ToolResult) -> ExecutionStatus:
    if not result.is_error:
        return ExecutionStatus.SUCCEEDED
    return ExecutionStatus.DENIED if result.meta.get("denied") else ExecutionStatus.FAILED


async def _replay_step(
    request: Request, ctx: ExecutionContext, tool: str, slot: str, state: str, key: str
) -> None:
    """A repeat that did not reach the server is a step of the run too."""
    async with request.app.state.journal.span(
        ctx.execution_id, tool, SpanKind.TOOL, namespace_id=ctx.namespace_id,
        attempt_id=ctx.attempt.id, agent_id=ctx.agent.id,
        attributes={"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": tool,
                    "yorath.slot": slot, "yorath.replayed": state == "done",
                    "yorath.idempotency.state": state, "yorath.idempotency.key": key,
                    "yorath.source_address": source_address(request)},
    ):  # fmt: skip
        pass


@router.post("/slots/{slot}/{operation}")
async def call_operation(slot: str, operation: str, request: Request, db: Db):
    try:
        key, deployment = await caller(request, db)
    except Refused as exc:
        return exc.response
    try:
        arguments = await request.json()
    except ValueError:
        return problem(422, "invalid_arguments", "the body is a JSON object of arguments")
    if not isinstance(arguments, dict):
        return problem(422, "invalid_arguments", "the body is a JSON object of arguments")
    scope = [*sorted(request.query_params.keys()), *sorted(set(arguments) & SCOPE_FIELDS)]
    scope += [h for h in SCOPE_HEADERS if h in request.headers]
    if scope:
        return await _scope_refusal(request, deployment, slot, operation, scope)
    try:
        correlation = run_id(request.headers)
    except RunError as exc:
        return problem(exc.status, exc.code, str(exc))
    _, _, bindings = await _card_and_bindings(db, deployment)
    tool = tool_for(bindings, slot, operation)
    described = (await request.app.state.tool_gateway.describe(bindings))[0].get(tool)
    if described is not None and (wrong := _check_arguments(arguments, described)):
        return problem(422, "invalid_arguments", wrong)
    row = await _effect(db, described)
    writes = row is not None and row.effect in (Effect.WRITE, Effect.SEND)
    idem_key = (request.headers.get(idempotency.HEADER) or "").strip()
    if writes and not idem_key:
        return problem(
            400, "idempotency_key_required",
            f"{operation} changes an outside system: send {idempotency.HEADER}",
        )  # fmt: skip
    if len(idem_key) > idempotency.MAX_KEY:
        return problem(400, "bad_idempotency_key", f"up to {idempotency.MAX_KEY} characters")
    state = request.app.state
    try:
        ctx, _ = await run_context(
            db, state.journal, state.settings.agents_dir, key=key, deployment=deployment,
            correlation=correlation, claimed=claims(request.headers),
            source=source_address(request),
        )  # fmt: skip
    except RunError as exc:
        return problem(exc.status, exc.code, str(exc))
    state.contexts.add(ctx)
    try:
        return await _perform(
            request, db, ctx, slot, tool, arguments, row if writes else None, idem_key
        )
    finally:
        state.contexts.remove(ctx.execution_id, ctx)
        if correlation is None:
            if not ctx.finished:
                await finish(ctx, db, state.journal, ExecutionStatus.SUCCEEDED)
        else:
            await touch(db, ctx)


async def _perform(
    request: Request,
    db: AsyncSession,
    ctx: ExecutionContext,
    slot: str,
    tool: str,
    arguments: dict[str, Any],
    writes: Operation | None,
    idem_key: str,
) -> JSONResponse:
    state = request.app.state
    record = None
    if writes is not None:
        claimed = await idempotency.claim(
            db, deployment_id=ctx.deployment.id, operation_id=writes.id, key=idem_key,
            digest=idempotency.request_hash(slot, tool, arguments), execution_id=ctx.execution_id,
        )  # fmt: skip
        record = claimed.record
        if not claimed.fresh:
            return await _repeat(request, db, ctx, slot, tool, arguments, record, idem_key)
    attributes: dict[str, Any] = {"yorath.source_address": source_address(request)}
    if idem_key:
        attributes["yorath.idempotency.key"] = idem_key
    meta = {IDEMPOTENCY_META: idem_key} if idem_key else None
    result = await state.tool_gateway.call_tool(
        ctx, db, tool, {**arguments, "slot": slot}, meta=meta, attributes=attributes
    )
    status, body = _body(result, ctx)
    if record is not None:
        outcome = result.meta.get("outcome")
        reached = not (result.meta.get("denied") or outcome == "none")
        settled = (
            None if not reached
            else IdempotencyState.UNKNOWN if outcome == "unknown"
            else IdempotencyState.DONE
        )  # fmt: skip
        await idempotency.settle(db, record, settled, status, body)
    if ctx.execution.correlation_id is None:
        await finish(ctx, db, state.journal, _status(result))
    return JSONResponse(body, status, media_type=PROBLEM if status >= 400 else None)


async def _repeat(
    request: Request,
    db: AsyncSession,
    ctx: ExecutionContext,
    slot: str,
    tool: str,
    arguments: dict[str, Any],
    record: Any,
    idem_key: str,
) -> JSONResponse:
    """A repeat with a known key: the first answer, or a refusal; never a second write."""
    if record.request_hash != idempotency.request_hash(slot, tool, arguments):
        return problem(
            422, "idempotency_key_reused",
            "this Idempotency-Key was used with other arguments",
            execution_id=str(ctx.execution_id),
        )  # fmt: skip
    if record.state is IdempotencyState.IN_PROGRESS:
        return problem(
            409, "idempotency_in_progress", "the first call with this key is still running",
            execution_id=str(ctx.execution_id),
        )  # fmt: skip
    journal = request.app.state.journal
    if record.state is IdempotencyState.UNKNOWN:
        await _replay_step(request, ctx, tool, slot, "unknown", idem_key)
        return problem(
            409, "result_unknown",
            "the first call with this key did not get an answer in time: it may have been done; "
            "nothing is written again",
            execution_id=str(ctx.execution_id),
            first_execution_id=str(record.execution_id) if record.execution_id else None,
        )  # fmt: skip
    await _replay_step(request, ctx, tool, slot, "done", idem_key)
    await journal.audit(
        AuditEventType.TOOL_REPLAYED,
        **ctx.audit_fields(),
        tool=tool,
        decision=Decision.PERMIT,
        details={"slot": slot, "idempotency_key": idem_key,
                 "first_execution_id": str(record.execution_id) if record.execution_id else None},
    )  # fmt: skip
    body = {**(record.result or {}), "replayed": True}
    status = record.status_code or 200
    return JSONResponse(body, status, media_type=PROBLEM if status >= 400 else None)


# ---- the model with a Deployment key ---------------------------------------------------------


async def model_context(db: AsyncSession, ctx: ExecutionContext) -> None:
    """A model call by a Deployment key carries the highest class the Deployment can read: Yorath
    does not see what the workflow put into the prompt."""
    if ctx.runtime_ceiling is None:
        return
    conns = await connection_classes(db, ctx.deployment.id, ctx.namespace_id)
    assumed = model_context_class(ctx.card, ctx.runtime_ceiling, conns)
    ctx.max_data_class_seen = higher(ctx.max_data_class_seen, assumed)


async def deployment_models(request: Request, db: AsyncSession) -> JSONResponse | dict:
    """``/v1/models`` with a Deployment key: the models bound to its ``model`` slot."""
    from yorath.control.deployments.bindings import model_allows
    from yorath.control.model import ModelResource
    from yorath.enforcement.namespaces import granted_model_ids

    try:
        _, deployment = await caller(request, db)
    except Refused as exc:
        return exc.response
    _, _, bindings = await _card_and_bindings(db, deployment)
    granted = await granted_model_ids(db, deployment.namespace_id)
    rows = (
        await db.scalars(
            select(ModelResource)
            .where(ModelResource.enabled.is_(True))
            .order_by(ModelResource.name)
        )
    ).all()
    models = bindings.models
    return {
        "object": "list",
        "data": [
            {"id": m.name, "object": "model", "created": int(m.created_at.timestamp()),
             "owned_by": "yorath", "context_length": m.context_length}
            for m in rows if m.id in granted and model_allows(models, m.name)
        ],
    }  # fmt: skip


async def deployment_chat(data: Any, request: Request, db: AsyncSession):
    """``/v1/chat/completions`` with a Deployment key: a step of the run of ``X-Yorath-Run`` (or
    an Execution of its own), the models of the ``model`` slot, the context class of an external
    runtime. A denial comes before the provider."""
    import time

    from yorath.enforcement.gateway import openai_format as fmt
    from yorath.enforcement.gateway.errors import GatewayDenied, GatewayError
    from yorath.enforcement.gateway.public import SSE_HEADERS, relay, with_first
    from yorath.runtime.agent_api import PREFIX
    from yorath.runtime.llm import ChatChunk, first_answer_chunk

    try:
        key, deployment = await caller(request, db)
        correlation = run_id(request.headers)
    except Refused as exc:
        return exc.response
    except RunError as exc:
        return problem(exc.status, exc.code, str(exc))
    if data.model.startswith(PREFIX):
        return fmt.error(403, "model_not_allowed", "a Deployment key calls models, not agents")
    state = request.app.state
    try:
        ctx, _ = await run_context(
            db, state.journal, state.settings.agents_dir, key=key, deployment=deployment,
            correlation=correlation, claimed=claims(request.headers),
            source=source_address(request),
        )  # fmt: skip
    except RunError as exc:
        return fmt.error(exc.status, exc.code, str(exc))
    await model_context(db, ctx)
    state.contexts.add(ctx)

    async def close(status: ExecutionStatus, error: str | None) -> None:
        state.contexts.remove(ctx.execution_id, ctx)
        async with state.sessions() as session:
            if correlation is None:
                await finish(ctx, session, state.journal, status, error=error)
            else:
                await touch(session, ctx)

    own = state.sessions()
    chunks = state.model_gateway.chat(ctx, own, fmt.chat_request(data))
    try:
        first = await first_answer_chunk(chunks)
    except StopAsyncIteration:
        first = ChatChunk(done=True)
    except GatewayDenied as exc:
        await own.close()
        await close(ExecutionStatus.DENIED, exc.code)
        return fmt.error(403, exc.code, exc.reason)
    except GatewayError as exc:
        await own.close()
        await close(ExecutionStatus.FAILED, exc.code)
        return fmt.error(502, exc.code, str(exc))
    parts = relay(request, ctx, with_first(first, chunks), own, last=lambda c: c.done, close=close)
    envelope = {
        "id": f"chatcmpl-{uuid.uuid4().hex}", "created": int(time.time()),
        "model": ctx.model.name if ctx.model else data.model,
        "yorath": {"execution_id": str(ctx.execution_id)},
    }  # fmt: skip
    if not data.stream:
        try:
            return await fmt.collect(envelope, await anext(parts), parts)
        except GatewayError as exc:
            return fmt.error(502, exc.code, str(exc))

    async def stream() -> AsyncIterator[bytes]:
        try:
            async for chunk in parts:
                for line in fmt.chunk_lines(envelope, chunk):
                    yield line
        except GatewayError as exc:
            yield fmt.line({"error": {"code": exc.code, "message": str(exc)}})
        yield b"data: [DONE]\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)
