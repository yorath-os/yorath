"""Deployments: create, bind slots, check before activation, follow a new revision, recheck.

A Deployment belongs to a Namespace and binds every slot of its Agent Revision to resources of
that Namespace (own or granted). The activation check returns ``{slot, code, detail}`` problems;
an active Deployment whose recheck finds one becomes ``degraded`` and starts no new Execution until
the cause is gone. Changes are staged in the caller's session with their audit events: the caller
commits once.
"""

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import EXTERNAL_RUNTIMES, AgentCard, SlotKind, SlotSpec
from yorath.control.deployments import external
from yorath.control.deployments.bindings import (
    AGENT_TOOL,
    ASSET_OPERATIONS,
    LOCAL_ANY,
    OPERATION_TOOLS,
    Bindings,
    BoundConnection,
    BoundOperation,
    BoundSlot,
)
from yorath.control.journal import AuditEventType, stage_audit
from yorath.control.model import (
    BUILTIN_PROVIDER,
    Agent,
    AgentRevision,
    BindingKind,
    Cluster,
    Connection,
    DataAsset,
    DataClass,
    Deployment,
    DeploymentBinding,
    DeploymentStatus,
    Execution,
    ExecutionTrigger,
    GrantKind,
    ModelResource,
    Namespace,
    Operation,
    OperationState,
    ResourceGrant,
    RevisionPolicy,
    ToolProvider,
)
from yorath.db import utcnow

KIND_OF_SLOT = {
    SlotKind.DATA: BindingKind.DATA_ASSET,
    SlotKind.MODEL: BindingKind.MODEL_RESOURCE,
    SlotKind.AGENT: BindingKind.AGENT,
    SlotKind.TOOL: BindingKind.OPERATION,
    SlotKind.CHANNEL: BindingKind.CONNECTION,
}


class DeploymentError(Exception):
    def __init__(
        self, status: int, code: str, message: str, problems: list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(message)
        self.status, self.code, self.problems = status, code, problems


@dataclass(frozen=True)
class Problem:
    slot: str
    code: str
    detail: str
    operation: str | None = None  # the operation the problem is about (a tool or channel slot)

    def as_dict(self) -> dict[str, str]:
        out = {"slot": self.slot, "code": self.code, "detail": self.detail}
        if self.operation is not None:
            out["operation"] = self.operation
        return out


def card_of(revision: AgentRevision) -> AgentCard:
    """The header of a revision as stored; a revision of the removed format has no slots."""
    return AgentCard.model_validate(revision.front_matter)


async def latest_revision(session: AsyncSession, agent_id: uuid.UUID) -> AgentRevision | None:
    return await session.scalar(
        select(AgentRevision)
        .where(AgentRevision.agent_id == agent_id)
        .order_by(AgentRevision.revision_no.desc())
        .limit(1)
    )


async def deployment_of(
    session: AsyncSession, agent_id: uuid.UUID, namespace_id: uuid.UUID
) -> Deployment | None:
    """The agent's Deployment in the Namespace: there is at most one. Read fresh: a recheck in
    another session may have just degraded it."""
    return await session.scalar(
        select(Deployment)
        .where(Deployment.agent_id == agent_id, Deployment.namespace_id == namespace_id)
        .execution_options(populate_existing=True)
    )


async def binding_rows(session: AsyncSession, deployment_id: uuid.UUID) -> list[DeploymentBinding]:
    return list(
        (
            await session.scalars(
                select(DeploymentBinding)
                .where(DeploymentBinding.deployment_id == deployment_id)
                .order_by(DeploymentBinding.slot, DeploymentBinding.position)
            )
        ).all()
    )


async def _names(
    session: AsyncSession, model: type[ModelResource] | type[Agent], ids: set[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await session.execute(select(model.id, model.name).where(model.id.in_(ids)))
    return {i: n for i, n in rows.all()}


async def bindings_of(session: AsyncSession, deployment: Deployment, card: AgentCard) -> Bindings:
    """The runtime view of the Deployment: the slots of the card with their bound resources. A
    binding of a slot the card does not declare gives nothing."""
    rows = await binding_rows(session, deployment.id)
    models = await _names(
        session, ModelResource,
        {r.resource_id for r in rows if r.resource_kind is BindingKind.MODEL_RESOURCE
         and r.resource_id},
    )  # fmt: skip
    agents = await _names(
        session, Agent,
        {r.resource_id for r in rows if r.resource_kind is BindingKind.AGENT and r.resource_id},
    )  # fmt: skip
    operations = await _operations(
        session, {r.resource_id for r in rows if r.resource_kind is BindingKind.OPERATION}
    )
    connections = await _connections(
        session, {r.resource_id for r in rows if r.resource_kind is BindingKind.CONNECTION}
    )
    by_slot: dict[str, list[DeploymentBinding]] = {}
    for row in rows:
        by_slot.setdefault(row.slot, []).append(row)
    slots: dict[str, BoundSlot] = {}
    for name, spec in card.requires.items():
        bound = by_slot.get(name, [])
        if spec.kind is SlotKind.DATA:
            slots[name] = BoundSlot(
                name, spec, assets=tuple(r.resource_id for r in bound if r.resource_id)
            )
        elif spec.kind is SlotKind.MODEL:
            names = [r.resource_name or models.get(r.resource_id) for r in bound]  # type: ignore[arg-type]
            slots[name] = BoundSlot(name, spec, models=tuple(n for n in names if n))
        elif spec.kind is SlotKind.AGENT:
            found = [agents.get(r.resource_id) for r in bound if r.resource_id]
            slots[name] = BoundSlot(name, spec, agents=tuple(a for a in found if a))
        else:
            connection = next(
                (connections[r.resource_id] for r in bound
                 if r.resource_kind is BindingKind.CONNECTION and r.resource_id in connections),
                None,
            )  # fmt: skip
            if spec.kind is SlotKind.TOOL:
                ops = tuple(
                    operations[r.resource_id] for r in bound
                    if r.resource_kind is BindingKind.OPERATION and r.resource_id in operations
                )  # fmt: skip
            else:  # a channel: the operations it names, on the provider of its Connection
                ops = (
                    tuple(await _provider_operations(session, connection.provider, spec.operations))
                    if connection
                    else ()
                )
            slots[name] = BoundSlot(name, spec, operations=ops, connection=connection)
    return Bindings(slots)


async def _operations(
    session: AsyncSession, ids: set[uuid.UUID | None]
) -> dict[uuid.UUID, BoundOperation]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    rows = await session.execute(
        select(Operation.id, Operation.name, Operation.offered, ToolProvider.name)
        .join(ToolProvider, ToolProvider.id == Operation.provider_id)
        .where(Operation.id.in_(ids))
    )
    return {i: BoundOperation(p, n, i, o) for i, n, o, p in rows.all()}


async def _provider_operations(
    session: AsyncSession, provider: str, names: list[str]
) -> list[BoundOperation]:
    rows = await session.execute(
        select(Operation.id, Operation.name, Operation.offered)
        .join(ToolProvider, ToolProvider.id == Operation.provider_id)
        .where(ToolProvider.name == provider, Operation.name.in_(names))
    )
    found = {n: (i, o) for i, n, o in rows.all()}
    return [BoundOperation(provider, n, *found[n]) for n in names if n in found]


async def _connections(
    session: AsyncSession, ids: set[uuid.UUID | None]
) -> dict[uuid.UUID, BoundConnection]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    rows = await session.execute(
        select(Connection.id, Connection.name, ToolProvider.name)
        .join(ToolProvider, ToolProvider.id == Connection.provider_id)
        .where(Connection.id.in_(ids))
    )
    return {i: BoundConnection(i, n, p) for i, n, p in rows.all()}


# ---- references -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Ref:
    kind: BindingKind
    resource_id: uuid.UUID | None = None
    resource_name: str | None = None


def _uuid(text: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(text)
    except ValueError:
        return None


async def resolve_ref(
    session: AsyncSession, namespace_id: uuid.UUID, slot: str, spec: SlotSpec, ref: str
) -> Ref | None:
    """A reference of a binding: a source by its name in the Namespace or by id (a granted one),
    a model or an agent by name, an operation as ``<provider>.<operation>``, a Connection by its
    name in the Namespace or by id. ``None`` when nothing has that name. An id is not checked here:
    the activation check answers for it without saying whose it is."""
    kind = KIND_OF_SLOT[spec.kind]
    if spec.kind is SlotKind.DATA:
        if (found := _uuid(ref)) is not None:
            return Ref(kind, resource_id=found)  # checked by the activation check, like any id
        asset = await session.scalar(
            select(DataAsset.id).where(
                DataAsset.namespace_id == namespace_id, DataAsset.name == ref
            )
        )
        return Ref(kind, resource_id=asset) if asset else None
    if spec.kind is SlotKind.MODEL:
        if ref == LOCAL_ANY:
            return Ref(kind, resource_name=LOCAL_ANY)
        model = await session.scalar(
            select(ModelResource.id).where(
                ModelResource.name == ref, ModelResource.name != "local/embeddings"
            )
        )  # a chat model: the embeddings model answers no question
        return Ref(kind, resource_id=model) if model else None
    if spec.kind is SlotKind.AGENT:
        agent = await session.scalar(select(Agent.id).where(Agent.name == ref))
        return Ref(kind, resource_id=agent) if agent else None
    provider, dot, operation = ref.partition(".")
    if spec.kind is SlotKind.TOOL and dot:
        found_op = await session.scalar(
            select(Operation.id)
            .join(ToolProvider, ToolProvider.id == Operation.provider_id)
            .where(ToolProvider.name == provider, Operation.name == operation)
        )
        return Ref(BindingKind.OPERATION, resource_id=found_op) if found_op else None
    if (found := _uuid(ref)) is not None:
        return Ref(BindingKind.CONNECTION, resource_id=found)
    connection = await session.scalar(
        select(Connection.id).where(Connection.namespace_id == namespace_id, Connection.name == ref)
    )
    return Ref(BindingKind.CONNECTION, resource_id=connection) if connection else None


async def _refs(
    session: AsyncSession, namespace_id: uuid.UUID, card: AgentCard, bindings: dict[str, list[str]]
) -> dict[str, list[Ref]]:
    out: dict[str, list[Ref]] = {}
    for slot, refs in bindings.items():
        spec = card.requires.get(slot)
        if spec is None and not refs:
            out[slot] = []  # unbinding a slot the revision no longer declares
            continue
        if spec is None:
            raise DeploymentError(422, "unknown_slot", f"the agent revision has no slot {slot}")
        resolved: list[Ref] = []
        for ref in refs:
            found = await resolve_ref(session, namespace_id, slot, spec, ref)
            if found is None:
                what = {"data": "source", "model": "model", "agent": "agent",
                        "tool": "operation or connection", "channel": "connection"}  # fmt: skip
                raise DeploymentError(
                    422, "unknown_resource",
                    f"slot {slot}: no {what[spec.kind.value]} {ref} in this Namespace",
                )  # fmt: skip
            if found not in resolved:
                resolved.append(found)
        out[slot] = resolved
    return out


async def _replace_bindings(
    session: AsyncSession, deployment: Deployment, refs: dict[str, list[Ref]]
) -> None:
    await session.execute(
        delete(DeploymentBinding).where(
            DeploymentBinding.deployment_id == deployment.id,
            DeploymentBinding.slot.in_(list(refs)),
        )
    )
    for slot, items in refs.items():
        for position, ref in enumerate(items):
            session.add(
                DeploymentBinding(
                    deployment_id=deployment.id, slot=slot, resource_kind=ref.kind,
                    resource_id=ref.resource_id, resource_name=ref.resource_name,
                    position=position,
                )
            )  # fmt: skip
    await session.flush()


# ---- the check ------------------------------------------------------------------------------


async def _grant(
    session: AsyncSession, kind: GrantKind, resource_id: uuid.UUID, namespace_id: uuid.UUID
) -> tuple[ResourceGrant | None, bool]:
    """The live grant of the resource to the Namespace, and whether any grant ever existed."""
    rows = (
        await session.scalars(
            select(ResourceGrant)
            .where(
                ResourceGrant.resource_kind == kind,
                ResourceGrant.resource_id == resource_id,
                ResourceGrant.to_namespace_id == namespace_id,
            )
            .order_by(ResourceGrant.created_at.desc())
        )
    ).all()
    live = next((g for g in rows if g.revoked_at is None), None)
    return live, bool(rows)


async def _check_asset(
    session: AsyncSession, namespace_id: uuid.UUID, slot: str, spec: SlotSpec, asset_id: uuid.UUID
) -> list[Problem]:
    asset = await session.get(DataAsset, asset_id)
    hidden = "the bound source is neither in this Namespace nor granted to it"
    if asset is None:
        return [Problem(slot, "resource_not_in_namespace", hidden)]
    out: list[Problem] = []
    if asset.namespace_id != namespace_id:
        grant, ever = await _grant(session, GrantKind.DATA_ASSET, asset.id, namespace_id)
        if not ever:
            return [Problem(slot, "resource_not_in_namespace", hidden)]
        granted = set(grant.operations) if grant else set()
        for op in spec.operations:
            if op not in granted:
                state = "was revoked" if grant is None else f"does not include {op}"
                out.append(
                    Problem(
                        slot, "operation_not_granted",
                        f"the grant of source {asset.name} to this Namespace {state} "
                        f"(slot needs {op})",
                    )
                )  # fmt: skip
        if grant is None:
            return out
    supported = ASSET_OPERATIONS[asset.kind]
    for op in spec.operations:
        if op not in supported:
            out.append(
                Problem(
                    slot, "operation_not_supported",
                    f"source {asset.name} holds {asset.kind.value} and does not support {op}",
                )
            )  # fmt: skip
    if not asset.enabled:
        out.append(Problem(slot, "resource_disabled", f"source {asset.name} is disabled"))
    if asset.data_class.rank > spec.ceiling.rank:
        out.append(
            Problem(
                slot, "class_above_slot",
                f"source {asset.name} is {asset.data_class.value}, above the slot ceiling "
                f"{spec.ceiling.value}",
            )
        )  # fmt: skip
    return out


def max_class(model: ModelResource) -> DataClass | None:
    ranked = [DataClass(c) for c in model.allowed_data_classes]
    return max(ranked, key=lambda c: c.rank, default=None)


async def _check_model(
    session: AsyncSession, namespace_id: uuid.UUID, slot: str, row: DeploymentBinding
) -> tuple[list[Problem], ModelResource | None]:
    if row.resource_name == LOCAL_ANY or row.resource_id is None:
        return [], None
    model = await session.get(ModelResource, row.resource_id)
    hidden = "the bound model is not granted to this Namespace"
    if model is None:
        return [Problem(slot, "resource_not_in_namespace", hidden)], None
    if model.namespace_id is not None and model.namespace_id != namespace_id:
        return [Problem(slot, "resource_not_in_namespace", hidden)], None
    if model.namespace_id is None:
        grant, ever = await _grant(session, GrantKind.MODEL_RESOURCE, model.id, namespace_id)
        if grant is None or "invoke" not in grant.operations:
            if ever:
                text = f"the grant of model {model.name} to this Namespace was revoked"
                return [Problem(slot, "operation_not_granted", text)], None
            return [Problem(slot, "resource_not_in_namespace", hidden)], None
    if not model.enabled:
        return [Problem(slot, "resource_disabled", f"model {model.name} is disabled")], model
    return [], model


async def _check_agent(
    session: AsyncSession, namespace_id: uuid.UUID, slot: str, agent_id: uuid.UUID
) -> list[Problem]:
    """A recipient needs a Deployment in the same Namespace that is not a draft. A disabled one is
    refused at the call, as before: the caller keeps working without it."""
    target = await session.scalar(
        select(Deployment).where(
            Deployment.agent_id == agent_id, Deployment.namespace_id == namespace_id
        )
    )
    if target is None or target.status is DeploymentStatus.DRAFT:
        return [
            Problem(
                slot, "resource_not_in_namespace",
                "the bound agent has no activated Deployment in this Namespace",
            )
        ]  # fmt: skip
    return []


async def _catalog(session: AsyncSession, where: Any) -> list[tuple[Operation, ToolProvider]]:
    rows = await session.execute(
        select(Operation, ToolProvider)
        .join(ToolProvider, ToolProvider.id == Operation.provider_id)
        .where(where)
        .execution_options(populate_existing=True)
    )
    return [(o, p) for o, p in rows.all()]


def _operation_state(slot: str, op: Operation, provider: ToolProvider) -> list[Problem]:
    """An operation that cannot be called now: disabled, unconfirmed, removed, a new contract."""
    ref = f"{provider.name}.{op.name}"
    if not provider.enabled:
        return [
            Problem(slot, "operation_disabled", f"provider {provider.name} is disabled", op.name)
        ]
    if not op.enabled:
        return [Problem(slot, "operation_disabled", f"operation {ref} is disabled", op.name)]
    if op.state is OperationState.PENDING:
        text = f"operation {ref} waits for the owner to confirm it"
        return [Problem(slot, "operation_disabled", text, op.name)]
    if op.state is OperationState.REMOVED:
        text = f"provider {provider.name} no longer has operation {op.name}"
        return [Problem(slot, "operation_disabled", text, op.name)]
    if op.state is OperationState.CONTRACT_CHANGED:
        text = f"the contract of {ref} changed: the owner has to confirm the new version"
        return [Problem(slot, "contract_changed", text, op.name)]
    return []


async def _check_builtin(session: AsyncSession, slot: str, names: list[str]) -> list[Problem]:
    """A data or agent slot works through built-in operations: one disabled by the owner stops
    it like any other."""
    out: list[Problem] = []
    for op, provider in await _catalog(
        session, (ToolProvider.name == BUILTIN_PROVIDER) & Operation.name.in_(names)
    ):
        out += _operation_state(slot, op, provider)
    return out


async def _check_connection(
    session: AsyncSession, namespace_id: uuid.UUID, slot: str, connection_id: uuid.UUID
) -> tuple[list[Problem], Connection | None]:
    connection = await session.get(Connection, connection_id, populate_existing=True)
    if connection is None or connection.namespace_id != namespace_id:
        text = "the bound connection is not in this Namespace"
        return [Problem(slot, "resource_not_in_namespace", text)], None
    if not connection.enabled:
        text = f"connection {connection.name} is disabled"
        return [Problem(slot, "connection_disabled", text)], connection
    return [], connection


async def _check_operations(
    session: AsyncSession,
    namespace_id: uuid.UUID,
    slot: str,
    spec: SlotSpec,
    bound: list[DeploymentBinding],
) -> list[Problem]:
    """A tool slot: its bound operations, each callable, declared by the header and allowed by the
    Connection when its provider needs one. A channel slot: exactly one Connection that allows
    every operation the slot names."""
    out: list[Problem] = []
    links = [r.resource_id for r in bound if r.resource_kind is BindingKind.CONNECTION]
    op_ids = [r.resource_id for r in bound if r.resource_kind is BindingKind.OPERATION]
    if len(links) > 1:
        return [Problem(slot, "too_many_connections", f"slot {slot} binds one connection")]
    connection: Connection | None = None
    if links and links[0] is not None:
        problems, connection = await _check_connection(session, namespace_id, slot, links[0])
        out += problems
        if connection is None:
            return out
    if spec.kind is SlotKind.CHANNEL:
        if connection is None:
            return [*out, Problem(slot, "slot_unbound", f"slot {slot} needs a connection")]
        provider = await session.get(ToolProvider, connection.provider_id)
        assert provider is not None  # a foreign key
        found = {
            op.name: (op, p)
            for op, p in await _catalog(
                session,
                (Operation.provider_id == provider.id) & Operation.name.in_(spec.operations),
            )
        }
        for name in spec.operations:
            if name not in found:
                text = f"provider {provider.name} of connection {connection.name} has no {name}"
                out.append(Problem(slot, "operation_not_supported", text, name))
                continue
            out += _allowed(slot, connection, name)
            out += _operation_state(slot, *found[name])
        return out
    rows = await _catalog(session, Operation.id.in_([i for i in op_ids if i]))
    if len(rows) < len(op_ids):
        out.append(
            Problem(slot, "operation_disabled", "a bound operation is no longer in the catalog")
        )
    names = set()
    for op, provider in rows:
        names.add(op.name)
        if spec.operations and op.name not in spec.operations:
            text = f"slot {slot} does not declare {op.name}: the revision does not need it"
            out.append(Problem(slot, "operation_not_in_slot", text, op.name))
        out += _operation_state(slot, op, provider)
        if connection is not None and connection.provider_id != provider.id:
            text = f"connection {connection.name} is not a connection of provider {provider.name}"
            out.append(Problem(slot, "operation_not_supported", text, op.name))
        elif connection is not None:
            out += _allowed(slot, connection, op.name)
        elif provider.requires_connection:
            text = f"provider {provider.name} needs a connection bound to slot {slot}"
            out.append(Problem(slot, "connection_required", text, op.name))
    for name in spec.operations:
        if name not in names:
            text = f"slot {slot} needs {name}: no bound operation does it"
            out.append(Problem(slot, "operation_not_supported", text, name))
    return out


def _allowed(slot: str, connection: Connection, name: str) -> list[Problem]:
    if name in connection.allowed_operations:
        return []
    text = f"slot {slot}: connection {connection.name} does not allow {name}"
    return [Problem(slot, "operation_not_allowed", text, name)]


async def check(
    session: AsyncSession, deployment: Deployment, card: AgentCard, revision_no: int
) -> list[Problem]:
    """Problems that keep the Deployment from running; an empty list means it may be active."""
    rows = await binding_rows(session, deployment.id)
    out: list[Problem] = []
    by_slot: dict[str, list[DeploymentBinding]] = {}
    for row in rows:
        by_slot.setdefault(row.slot, []).append(row)
    for slot in sorted(set(by_slot) - set(card.requires)):
        out.append(
            Problem(
                slot, "unknown_slot",
                f"slot {slot} is bound, but revision {revision_no} does not declare it",
            )
        )  # fmt: skip
    default_model: ModelResource | None = None
    for slot, spec in card.requires.items():
        bound = by_slot.get(slot, [])
        if not bound:
            if not spec.optional:
                out.append(Problem(slot, "slot_unbound", f"slot {slot} is not bound"))
            continue
        for position, row in enumerate(bound):
            if spec.kind is SlotKind.DATA and row.resource_id:
                out += await _check_asset(
                    session, deployment.namespace_id, slot, spec, row.resource_id
                )
            elif spec.kind is SlotKind.MODEL:
                problems, model = await _check_model(session, deployment.namespace_id, slot, row)
                out += problems
                if position == 0:
                    default_model = model
            elif spec.kind is SlotKind.AGENT and row.resource_id:
                out += await _check_agent(session, deployment.namespace_id, slot, row.resource_id)
        if spec.kind in (SlotKind.TOOL, SlotKind.CHANNEL):
            out += await _check_operations(session, deployment.namespace_id, slot, spec, bound)
        elif spec.kind in (SlotKind.DATA, SlotKind.AGENT):
            names = (
                [OPERATION_TOOLS[o] for o in spec.operations]
                if spec.kind is SlotKind.DATA
                else [AGENT_TOOL]
            )
            out += await _check_builtin(session, slot, names)
    ceiling = await external.ceiling_of(session, deployment, card)
    connections: dict[str, DataClass] = {}
    if ceiling is not None:
        connections = await external.connection_classes(
            session, deployment.id, deployment.namespace_id
        )
        out += await _check_runtime_ceiling(session, card, ceiling, by_slot, connections)
    model_slot = card.model_slot
    if default_model is not None and model_slot is not None:
        needed = (
            Bindings({n: BoundSlot(n, s) for n, s in card.requires.items()}).ceiling
            if ceiling is None  # the highest class the data and model slots let through
            else external.model_context_class(card, ceiling, connections)
        )
        allowed = max_class(default_model)
        if allowed is None or allowed.rank < needed.rank:
            out.append(
                Problem(
                    model_slot, "model_class_too_low",
                    f"default model {default_model.name} allows up to "
                    f"{allowed.value if allowed else 'no class'}, the slots need {needed.value}",
                )
            )  # fmt: skip
    return out


async def _check_runtime_ceiling(
    session: AsyncSession,
    card: AgentCard,
    ceiling: DataClass,
    by_slot: dict[str, list[DeploymentBinding]],
    connections: dict[str, DataClass],
) -> list[Problem]:
    """An external runtime gets nothing above its ceiling: a source or a Connection of a higher
    class keeps the Deployment from activating."""
    out: list[Problem] = []
    for slot, spec in card.requires.items():
        if spec.kind is SlotKind.DATA:
            for row in by_slot.get(slot, []):
                asset = await session.get(DataAsset, row.resource_id) if row.resource_id else None
                if asset is not None and asset.data_class.rank > ceiling.rank:
                    out.append(
                        Problem(
                            slot, "runtime_class_too_low",
                            f"source {asset.name} is {asset.data_class.value}, runtime "
                            f"{card.runtime} may receive up to {ceiling.value}",
                        )
                    )  # fmt: skip
        elif slot in connections and connections[slot].rank > ceiling.rank:
            out.append(
                Problem(
                    slot, "runtime_class_too_low",
                    f"the connection of slot {slot} returns {connections[slot].value}, runtime "
                    f"{card.runtime} may receive up to {ceiling.value}",
                )
            )  # fmt: skip
    return out


# ---- status ---------------------------------------------------------------------------------


async def binding_names(session: AsyncSession, deployment: Deployment) -> dict[str, list[str]]:
    """{slot: [names]} for the audit and the views; a source not reachable is shown by id."""
    rows = await binding_rows(session, deployment.id)
    models = await _names(
        session, ModelResource,
        {r.resource_id for r in rows if r.resource_kind is BindingKind.MODEL_RESOURCE
         and r.resource_id},
    )  # fmt: skip
    agents = await _names(
        session, Agent,
        {r.resource_id for r in rows if r.resource_kind is BindingKind.AGENT and r.resource_id},
    )  # fmt: skip
    operations = await _operations(
        session, {r.resource_id for r in rows if r.resource_kind is BindingKind.OPERATION}
    )
    out: dict[str, list[str]] = {}
    for row in rows:
        if row.resource_name:
            name = row.resource_name
        elif row.resource_kind is BindingKind.OPERATION:
            bound = operations.get(row.resource_id)  # type: ignore[arg-type]
            name = bound.ref if bound else str(row.resource_id)
        elif row.resource_kind is BindingKind.CONNECTION:
            connection = await session.get(Connection, row.resource_id)
            visible = connection is not None and connection.namespace_id == deployment.namespace_id
            name = connection.name if visible and connection else str(row.resource_id)
        elif row.resource_kind is BindingKind.DATA_ASSET:
            asset = await session.get(DataAsset, row.resource_id)
            visible = asset is not None and (
                asset.namespace_id == deployment.namespace_id
                or (await _grant(session, GrantKind.DATA_ASSET, asset.id, deployment.namespace_id))[
                    0
                ]
                is not None
            )
            name = asset.name if visible and asset else str(row.resource_id)
        elif row.resource_kind is BindingKind.MODEL_RESOURCE:
            name = models.get(row.resource_id, str(row.resource_id))  # type: ignore[arg-type]
        else:
            name = agents.get(row.resource_id, str(row.resource_id))  # type: ignore[arg-type]
        out.setdefault(row.slot, []).append(name)
    return out


async def _audit(
    session: AsyncSession,
    kind: AuditEventType,
    deployment: Deployment,
    revision: AgentRevision,
    actor_id: uuid.UUID | None,
    **details: Any,
) -> None:
    stage_audit(
        session, kind,
        namespace_id=deployment.namespace_id, actor_principal_id=actor_id,
        agent_id=deployment.agent_id, agent_revision_id=revision.id,
        details={
            "deployment_id": str(deployment.id), "revision": revision.revision_no,
            "bindings": await binding_names(session, deployment), **details,
        },
    )  # fmt: skip


async def refresh(
    session: AsyncSession, deployment: Deployment, actor_id: uuid.UUID | None = None
) -> list[Problem]:
    """Repeats the check: an active Deployment with a problem becomes ``degraded``, a degraded one
    without problems is ``active`` again; a draft or a disabled one only records the problems."""
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None  # a foreign key
    problems = await _check_revision(session, deployment, revision)
    deployment.problems = [p.as_dict() for p in problems]
    if deployment.status is DeploymentStatus.ACTIVE and problems:
        deployment.status = DeploymentStatus.DEGRADED
        await _audit(
            session, AuditEventType.DEPLOYMENT_DEGRADED, deployment, revision, actor_id,
            problems=deployment.problems,
        )  # fmt: skip
    elif deployment.status is DeploymentStatus.DEGRADED and not problems:
        deployment.status = DeploymentStatus.ACTIVE
        await _audit(
            session, AuditEventType.DEPLOYMENT_ACTIVATED, deployment, revision, actor_id,
            restored=True,
        )  # fmt: skip
    await session.flush()
    return problems


async def _check_revision(
    session: AsyncSession, deployment: Deployment, revision: AgentRevision
) -> list[Problem]:
    try:
        card = card_of(revision)
    except ValueError as exc:  # a revision of the removed header format
        return [Problem("", "revision_invalid", f"revision {revision.revision_no}: {exc}")]
    return await check(session, deployment, card, revision.revision_no)


async def recheck(session: AsyncSession, namespace_id: uuid.UUID | None = None) -> None:
    """Rechecks every Deployment (of one Namespace): after a grant is revoked, a source or a model
    is disabled or changes its class, an agent Deployment is disabled. Commits."""
    query = select(Deployment).order_by(Deployment.created_at)
    if namespace_id is not None:
        query = query.where(Deployment.namespace_id == namespace_id)
    for deployment in (await session.scalars(query)).all():
        await refresh(session, deployment)
    await session.commit()


async def follow_revision(session: AsyncSession, revision: AgentRevision) -> None:
    """A new revision of the agent: every Deployment with ``revision_policy: latest`` moves to it
    and is checked again; a pinned one stays where it is."""
    rows = (
        await session.scalars(
            select(Deployment).where(
                Deployment.agent_id == revision.agent_id,
                Deployment.revision_policy == RevisionPolicy.LATEST,
            )
        )
    ).all()
    for deployment in rows:
        deployment.agent_revision_id = revision.id
        await refresh(session, deployment)


# ---- admin operations -----------------------------------------------------------------------


async def _cluster_id(session: AsyncSession) -> uuid.UUID:
    cluster = await session.scalar(select(Cluster.id).order_by(Cluster.created_at).limit(1))
    if cluster is None:
        raise DeploymentError(503, "no_cluster", "the cluster is not created (yorath bootstrap)")
    return cluster


async def create(
    session: AsyncSession,
    namespace_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    agent_name: str,
    bindings: dict[str, list[str]],
    *,
    revision_policy: RevisionPolicy = RevisionPolicy.LATEST,
    customized: bool = True,
) -> Deployment:
    """A ``draft`` Deployment of the agent's latest revision with the given bindings."""
    agent = await session.scalar(select(Agent).where(Agent.name == agent_name))
    revision = await latest_revision(session, agent.id) if agent else None
    if agent is None or revision is None:
        raise DeploymentError(404, "agent_not_found", f"agent {agent_name} is not registered")
    if await deployment_of(session, agent.id, namespace_id) is not None:
        raise DeploymentError(
            409, "deployment_exists", f"agent {agent_name} already has a Deployment here"
        )
    card = card_of(revision)
    refs = await _refs(session, namespace_id, card, bindings)
    deployment = Deployment(
        namespace_id=namespace_id, agent_id=agent.id, agent_revision_id=revision.id,
        cluster_id=await _cluster_id(session), desired_instances=0,
        status=DeploymentStatus.DRAFT, revision_policy=revision_policy,
        customized_at=utcnow() if customized else None,
    )  # fmt: skip
    session.add(deployment)
    await session.flush()
    await _replace_bindings(session, deployment, refs)
    deployment.problems = [
        p.as_dict() for p in await check(session, deployment, card, revision.revision_no)
    ]
    await _audit(session, AuditEventType.DEPLOYMENT_CREATED, deployment, revision, actor_id)
    return deployment


async def set_bindings(
    session: AsyncSession,
    deployment: Deployment,
    actor_id: uuid.UUID | None,
    bindings: dict[str, list[str]],
    *,
    customized: bool = True,
) -> Deployment:
    """Replaces the bindings of the given slots; an empty list unbinds a slot. Other Deployments
    of the same revision are not touched."""
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    refs = await _refs(session, deployment.namespace_id, card_of(revision), bindings)
    await _replace_bindings(session, deployment, refs)
    if customized:
        deployment.customized_at = utcnow()
        await _audit(session, AuditEventType.DEPLOYMENT_UPDATED, deployment, revision, actor_id)
    await refresh(session, deployment, actor_id)
    return deployment


async def set_revision_policy(
    session: AsyncSession, deployment: Deployment, actor_id: uuid.UUID | None,
    policy: RevisionPolicy, revision_no: int | None = None,
) -> Deployment:  # fmt: skip
    """``latest`` moves the Deployment to the newest revision; ``pinned`` keeps it, or moves it
    to the named revision of the same agent."""
    if revision_no is not None:
        revision = await session.scalar(
            select(AgentRevision).where(
                AgentRevision.agent_id == deployment.agent_id,
                AgentRevision.revision_no == revision_no,
            )
        )
        if revision is None:
            raise DeploymentError(404, "revision_not_found", f"no revision {revision_no}")
        deployment.agent_revision_id = revision.id
    if policy is RevisionPolicy.LATEST:
        latest = await latest_revision(session, deployment.agent_id)
        assert latest is not None
        deployment.agent_revision_id = latest.id
    deployment.revision_policy = policy
    deployment.customized_at = utcnow()
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    await _audit(
        session, AuditEventType.DEPLOYMENT_UPDATED, deployment, revision, actor_id,
        revision_policy=policy.value,
    )  # fmt: skip
    await refresh(session, deployment, actor_id)
    return deployment


async def activate(
    session: AsyncSession, deployment: Deployment, actor_id: uuid.UUID | None
) -> Deployment:
    """``active`` when the check is empty; otherwise ``DeploymentError`` 422 with the problems
    and the status as it was."""
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    problems = await _check_revision(session, deployment, revision)
    deployment.problems = [p.as_dict() for p in problems]
    if problems:
        await session.flush()
        raise DeploymentError(
            422, "check_failed",
            "; ".join(f"slot {p.slot}: {p.code}" for p in problems),
            problems=deployment.problems,
        )  # fmt: skip
    deployment.status = DeploymentStatus.ACTIVE
    await _audit(session, AuditEventType.DEPLOYMENT_ACTIVATED, deployment, revision, actor_id)
    await session.flush()
    return deployment


async def disable(
    session: AsyncSession, deployment: Deployment, actor_id: uuid.UUID | None
) -> Deployment:
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    deployment.status = DeploymentStatus.DISABLED
    deployment.customized_at = utcnow()
    await _audit(session, AuditEventType.DEPLOYMENT_DISABLED, deployment, revision, actor_id)
    await session.flush()
    return deployment


async def set_external_class(
    session: AsyncSession, deployment: Deployment, actor_id: uuid.UUID | None, data_class: DataClass
) -> Deployment:
    """The class ceiling of an external runtime, chosen by the admin of the Namespace: never above
    the ceiling of its Runtime Type. Rechecks the Deployment."""
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    card = card_of(revision)
    if card.runtime not in EXTERNAL_RUNTIMES:
        raise DeploymentError(
            422, "not_an_external_runtime",
            f"agent {card.name} runs on {card.runtime}: Yorath controls it, there is no ceiling",
        )  # fmt: skip
    runtime = await external.runtime_type_ceiling(session, card.runtime)
    if data_class.rank > runtime.rank:
        raise DeploymentError(
            422, "above_runtime_ceiling",
            f"runtime {card.runtime} may receive up to {runtime.value} (set by the owner)",
        )  # fmt: skip
    before = deployment.external_data_class
    deployment.external_data_class = data_class
    deployment.customized_at = utcnow()
    await _audit(
        session, AuditEventType.DEPLOYMENT_UPDATED, deployment, revision, actor_id,
        external_data_class={"before": before.value if before else None, "after": data_class.value},
    )  # fmt: skip
    await refresh(session, deployment, actor_id)
    return deployment


# ---- views ----------------------------------------------------------------------------------


@dataclass
class DeploymentView:
    id: uuid.UUID
    namespace: str
    agent: str
    status: str
    revision_policy: str
    revision_no: int
    latest_revision_no: int
    requires: dict[str, dict[str, Any]]
    bindings: dict[str, list[str]]
    problems: list[dict[str, Any]] = field(default_factory=list)
    customized: bool = False
    runtime: str = "native"
    # an external runtime: the ceiling in force, what the admin chose, the owner's ceiling
    external: dict[str, Any] | None = None


async def _external_runs(session: AsyncSession, deployment_id: uuid.UUID) -> dict[str, int]:
    """Executions of the key and how many came without ``X-Yorath-Run``: those fall apart in the
    journal, one call each."""
    total, uncorrelated = (
        await session.execute(
            select(
                func.count(Execution.id),
                func.count(Execution.id).filter(Execution.correlation_id.is_(None)),
            ).where(
                Execution.deployment_id == deployment_id,
                Execution.trigger == ExecutionTrigger.EXTERNAL,
            )
        )
    ).one()
    return {"runs": int(total), "uncorrelated": int(uncorrelated)}


def slots_out(card: AgentCard) -> dict[str, dict[str, Any]]:
    return {
        name: {
            "kind": spec.kind.value,
            "operations": list(spec.operations),
            "max_class": spec.ceiling.value if spec.kind is SlotKind.DATA else (
                spec.max_class.value if spec.max_class else None
            ),
            "optional": spec.optional,
        }
        for name, spec in card.requires.items()
    }  # fmt: skip


async def view(session: AsyncSession, deployment: Deployment) -> DeploymentView:
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    agent = await session.get(Agent, deployment.agent_id)
    namespace = await session.get(Namespace, deployment.namespace_id)
    latest = await latest_revision(session, deployment.agent_id)
    assert revision is not None and agent is not None and namespace is not None
    external_view: dict[str, Any] | None = None
    runtime = "native"
    try:
        card = card_of(revision)
        requires = slots_out(card)
        runtime = card.runtime
        ceiling = await external.ceiling_of(session, deployment, card)
        if ceiling is not None:
            external_view = {
                "data_class": ceiling.value,
                "chosen": (
                    deployment.external_data_class.value if deployment.external_data_class else None
                ),
                "runtime_ceiling": (await external.runtime_type_ceiling(session, runtime)).value,
                **await _external_runs(session, deployment.id),
            }
    except ValueError:
        requires = {}
    return DeploymentView(
        id=deployment.id, namespace=namespace.name, agent=agent.name,
        status=deployment.status.value, revision_policy=deployment.revision_policy.value,
        revision_no=revision.revision_no,
        latest_revision_no=latest.revision_no if latest else revision.revision_no,
        requires=requires, bindings=await binding_names(session, deployment),
        problems=list(deployment.problems or []), customized=deployment.customized_at is not None,
        runtime=runtime, external=external_view,
    )  # fmt: skip
