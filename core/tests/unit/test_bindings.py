"""What a run gets from its bound slots: tools, slot choices, models, class ceiling (decision 48)."""

import uuid

from yorath.control.agents.loader import SlotKind, SlotSpec
from yorath.control.deployments.bindings import Bindings, BoundSlot
from yorath.control.model import DataClass
from yorath.enforcement.gateway.tools import with_slot

A, B = uuid.uuid7(), uuid.uuid7()


def data(name, ops, cls=None, assets=()):
    return BoundSlot(
        name, SlotSpec(kind=SlotKind.DATA, operations=ops, max_class=cls), assets=assets
    )


BOUND = Bindings(
    {
        "docs": data("docs", ["search", "read"], DataClass.CONFIDENTIAL, (A,)),
        "archive": data("archive", ["search"], DataClass.INTERNAL, (B,)),
        "records": data("records", ["query"], DataClass.RESTRICTED),  # nothing bound
        "model": BoundSlot("model", SlotSpec(kind=SlotKind.MODEL), models=("local/*", "openrouter/default")),
        "research": BoundSlot("research", SlotSpec(kind=SlotKind.AGENT), agents=("research-agent",)),
    }
)  # fmt: skip


def test_tools_come_only_from_bound_slots():
    assert BOUND.tool_names() == ["search_docs", "read_doc", "ask_agent"]
    assert BOUND.slots_for("search_docs") == ["docs", "archive"]
    assert BOUND.slots_for("read_doc") == ["docs"]
    assert BOUND.slots_for("query_records") == []  # the records slot is not bound


def test_model_list_default_and_ceiling():
    assert BOUND.models == ["local/*", "openrouter/default"]
    assert BOUND.default_model == "local/default"  # local/* alone stands for the pointer
    # the highest max_class of the data slots, bound or not: records is restricted
    assert BOUND.ceiling is DataClass.RESTRICTED
    narrowed = BOUND.with_models(["openrouter/default"])
    assert (narrowed.models, narrowed.default_model) == (
        ["openrouter/default"],
        "openrouter/default",
    )
    assert Bindings({}).ceiling is DataClass.INTERNAL and Bindings({}).default_model is None


def test_slot_argument_is_an_enum_required_only_when_ambiguous():
    schema = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}
    two = with_slot(schema, ["docs", "archive"])
    assert two["properties"]["slot"]["enum"] == ["docs", "archive"]
    assert two["required"] == ["query", "slot"]
    one = with_slot(schema, ["docs"])
    assert one["properties"]["slot"]["enum"] == ["docs"] and one["required"] == ["query"]
    # no id of a source or a model is ever an argument
    assert set(two["properties"]) == {"query", "slot"}
