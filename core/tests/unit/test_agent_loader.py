import pytest

from tests.fixtures.corpus import VALID, write
from yorath.control.agents.loader import AgentCard, AgentFileError, SlotKind, parse_agent_file
from yorath.control.model import AgentMode, DataClass


def test_parses_slots_and_keeps_extra_keys(tmp_path):
    parsed = parse_agent_file(write(tmp_path, "da.md", VALID))
    card = parsed.card
    assert card.name == "document-assistant"
    assert card.mode is AgentMode.DELEGATED
    assert list(card.requires) == ["docs", "model", "research"]
    docs = card.requires["docs"]
    assert (docs.kind, docs.operations, docs.max_class) == (
        SlotKind.DATA, ["search"], DataClass.CONFIDENTIAL
    )  # fmt: skip
    assert card.requires["research"].optional is True and card.model_slot == "model"
    assert parsed.front_matter["x-a2a-skill"] == "faq"
    assert parsed.body.startswith("Body:")
    assert len(parsed.sha256) == 64


def test_sha_changes_with_body(tmp_path):
    a = parse_agent_file(write(tmp_path, "a.md", VALID))
    b = parse_agent_file(write(tmp_path, "b.md", VALID + "\nOne more line.\n"))
    assert a.sha256 != b.sha256 and a.front_matter == b.front_matter


def test_missing_required_field_names_file(tmp_path):
    text = VALID.replace("mode: delegated\n", "")
    path = write(tmp_path, "broken.md", text)
    with pytest.raises(AgentFileError, match=r"broken\.md: mode"):
        parse_agent_file(path)


@pytest.mark.parametrize("field", ["tools", "data", "model", "models", "max_data_class"])
def test_removed_header_field_is_refused_by_name(tmp_path, field):
    value = {"data": "[team-docs]", "tools": "[search_docs]", "model": "local/default",
             "models": "[local/default]", "max_data_class": "internal"}[field]  # fmt: skip
    path = write(
        tmp_path,
        "old.md",
        VALID.replace("mode: delegated\n", f"mode: delegated\n{field}: {value}\n"),
    )
    with pytest.raises(AgentFileError) as exc:
        parse_agent_file(path)
    assert str(exc.value).startswith(f"{path}: Value error, field '{field}' is removed")


def test_slot_rules():
    base = {"name": "a-b", "mode": "delegated"}
    with pytest.raises(ValueError, match="needs one slot of kind model"):
        AgentCard.model_validate({**base, "requires": {}})
    with pytest.raises(ValueError, match="one slot of kind model, got a, b"):
        AgentCard.model_validate(
            {**base, "requires": {"a": {"kind": "model"}, "b": {"kind": "model"}}}
        )
    with pytest.raises(ValueError, match="a data slot needs operations"):
        AgentCard.model_validate(
            {**base, "requires": {"m": {"kind": "model"}, "d": {"kind": "data", "operations": []}}}
        )
    with pytest.raises(ValueError, match="got write"):
        AgentCard.model_validate(
            {**base, "requires": {"m": {"kind": "model"},
                                  "d": {"kind": "data", "operations": ["write"]}}}
        )  # fmt: skip
    with pytest.raises(ValueError, match="string_pattern_mismatch|should match pattern"):
        AgentCard.model_validate({**base, "requires": {"Docs": {"kind": "model"}}})
    # a runtime of its own needs no model slot; a data slot without a class is internal
    codex = AgentCard.model_validate({**base, "runtime": "codex", "requires": {}})
    assert codex.model_slot is None
    card = AgentCard.model_validate(
        {
            **base,
            "requires": {"m": {"kind": "model"}, "d": {"kind": "data", "operations": ["query"]}},
        }
    )
    assert card.requires["d"].ceiling is DataClass.INTERNAL


def test_no_front_matter(tmp_path):
    with pytest.raises(AgentFileError, match="front matter"):
        parse_agent_file(write(tmp_path, "plain.md", "# just text\n"))


def test_bad_name(tmp_path):
    with pytest.raises(AgentFileError, match="name"):
        parse_agent_file(write(tmp_path, "x.md", VALID.replace("document-assistant", "Doc A")))
