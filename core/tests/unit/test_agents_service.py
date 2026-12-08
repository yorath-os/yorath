from yorath.control.agents.service import card_out, control_level_for


def test_control_level_follows_runtime():
    assert control_level_for("native").value == "tool"
    assert control_level_for("codex").value == "sandbox"
    # OpenClaw and Hermes are connected agents with their own runtime: Yorath holds the model, entry and network
    assert control_level_for("openclaw").value == "gateway"
    assert control_level_for("hermes").value == "gateway"


def test_card_out_shows_slots_and_nothing_for_the_removed_format():
    card = card_out(
        {"name": "x-agent", "mode": "delegated",
         "requires": {"docs": {"kind": "data", "operations": ["search"]}, "model": {"kind": "model"}}}
    )  # fmt: skip
    assert {n: s.model_dump() for n, s in card.requires.items()} == {
        "docs": {
            "kind": "data",
            "operations": ["search"],
            "max_class": "internal",
            "optional": False,
        },
        "model": {"kind": "model", "operations": [], "max_class": None, "optional": False},
    }
    assert card.triggers == ["chat"]
    old = card_out({"name": "x-agent", "mode": "delegated", "data": ["team-docs"]})
    assert (old.requires, old.triggers) == ({}, [])
