"""What a run may use, from the slots of its revision and the bindings of its Deployment.

``Bindings`` is the read-only view the Gateway and the tools work with: which tools the agent is
offered (an operation of a data slot is one tool, an agent slot is ``ask_agent``, a tool slot gives
its bound catalog operations, a channel slot the operations it names on its Connection), which
sources a slot searches, which models and agents it reaches. It knows ids and names only; whether
an operation is enabled, a Connection allows it and a principal may use it is decided at each call.
"""

import uuid
from dataclasses import dataclass, field, replace

from yorath.control.agents.loader import AgentCard, SlotKind, SlotSpec
from yorath.control.model import BUILTIN_PROVIDER, AssetKind, DataClass

# operation of a data slot → the tool that performs it
OPERATION_TOOLS = {"search": "search_docs", "read": "read_doc", "query": "query_records"}
AGENT_TOOL = "ask_agent"
# operations a source of a kind supports
ASSET_OPERATIONS: dict[AssetKind, frozenset[str]] = {
    AssetKind.DOCUMENTS: frozenset({"search", "read"}),
    AssetKind.RECORDS: frozenset({"query"}),
}
# every local chat model of the catalog, as one binding of a model slot
LOCAL_ANY = "local/*"


def tool_name(provider: str, operation: str) -> str:
    """The name the model sees: a built-in operation keeps its short name, an external one is
    ``<provider>__<operation>`` (an OpenAI tool name has no dots)."""
    return operation if provider == BUILTIN_PROVIDER else f"{provider}__{operation}"


@dataclass(frozen=True)
class BoundOperation:
    """A catalog operation a slot gives: ``<provider>.<name>``."""

    provider: str
    name: str
    id: uuid.UUID | None = None
    offered: bool = True  # False: the core performs it itself, the model is not offered a tool

    @property
    def ref(self) -> str:
        return f"{self.provider}.{self.name}"

    @property
    def tool(self) -> str:
        return tool_name(self.provider, self.name)


@dataclass(frozen=True)
class BoundConnection:
    id: uuid.UUID
    name: str
    provider: str


@dataclass(frozen=True)
class BoundSlot:
    name: str
    spec: SlotSpec
    assets: tuple[uuid.UUID, ...] = ()
    models: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()
    # a tool slot: its bound operations; a channel slot: the operations it names, on the provider
    # of its Connection
    operations: tuple[BoundOperation, ...] = ()
    connection: BoundConnection | None = None

    @property
    def bound(self) -> bool:
        return bool(self.assets or self.models or self.agents or self.operations or self.connection)

    def offered(self) -> list[BoundOperation]:
        """The operations this slot gives the agent as tools; an unbound slot gives none."""
        if self.spec.kind is SlotKind.DATA:
            if not self.assets:
                return []
            return [
                BoundOperation(BUILTIN_PROVIDER, OPERATION_TOOLS[o]) for o in self.spec.operations
            ]
        if self.spec.kind is SlotKind.AGENT:
            return [BoundOperation(BUILTIN_PROVIDER, AGENT_TOOL)] if self.agents else []
        if self.spec.kind is SlotKind.CHANNEL and self.connection is None:
            return []
        declared = set(self.spec.operations)
        return [o for o in self.operations if o.offered and (not declared or o.name in declared)]

    def tool_names(self) -> list[str]:
        return [o.tool for o in self.offered()]

    def operation(self, tool: str) -> BoundOperation | None:
        """The operation behind a tool name, among everything bound to the slot: one the header
        does not declare is found too, so the Gateway can name it (``operation_not_in_slot``)."""
        found = [o for o in self.offered() if o.tool == tool]
        if not found and self.spec.kind in (SlotKind.TOOL, SlotKind.CHANNEL):
            found = [o for o in self.operations if o.tool == tool]
        return found[0] if found else None


@dataclass(frozen=True)
class Bindings:
    slots: dict[str, BoundSlot] = field(default_factory=dict)

    def slot(self, name: str) -> BoundSlot | None:
        return self.slots.get(name)

    def tool_names(self) -> list[str]:
        out: list[str] = []
        for slot in self.slots.values():
            out.extend(t for t in slot.tool_names() if t not in out)
        return out

    def slots_for(self, tool: str) -> list[str]:
        """Bound slots that offer the tool, in header order."""
        return [s.name for s in self.slots.values() if tool in s.tool_names()]

    def operation_for(self, tool: str) -> BoundOperation | None:
        """The operation behind a tool name of any bound slot, the first in header order."""
        for slot in self.slots.values():
            found = slot.operation(tool)
            if found is not None:
                return found
        return None

    @property
    def model_slot(self) -> BoundSlot | None:
        return next((s for s in self.slots.values() if s.spec.kind is SlotKind.MODEL), None)

    @property
    def models(self) -> list[str]:
        slot = self.model_slot
        return list(slot.models) if slot else []

    @property
    def default_model(self) -> str | None:
        """The first bound model; ``local/*`` alone means ``local/default``."""
        for name in self.models:
            return "local/default" if name == LOCAL_ANY else name
        return None

    @property
    def agents(self) -> list[str]:
        return [a for s in self.slots.values() for a in s.agents]

    @property
    def ceiling(self) -> DataClass:
        """The class ceiling of the run: the highest ``max_class`` of the data and model slots,
        ``internal`` when the header names none."""
        ranked = [
            s.spec.ceiling
            for s in self.slots.values()
            if s.spec.kind is SlotKind.DATA
            or (s.spec.kind is SlotKind.MODEL and s.spec.max_class is not None)
        ]
        return max(ranked, key=lambda c: c.rank, default=DataClass.INTERNAL)

    def with_models(self, models: list[str]) -> Bindings:
        """The same bindings with another model list (the models of an API key)."""
        slot = self.model_slot
        if slot is None:
            return self
        return Bindings({**self.slots, slot.name: replace(slot, models=tuple(models))})


def model_allows(models: list[str], name: str) -> bool:
    """Is the model in a model slot's binding; ``local/*`` covers every local chat model."""
    if name in models:
        return True
    return LOCAL_ANY in models and name.startswith("local/") and name != "local/embeddings"


def model_rank(models: list[str], name: str) -> int:
    """Order of a model in the binding: listed ones first, in the binding's order."""
    return models.index(name) if name in models else len(models)


def unbound(card: AgentCard) -> Bindings:
    """The slots of a revision with nothing bound: a run with no permissions."""
    return Bindings({n: BoundSlot(n, s) for n, s in card.requires.items()})
