"""Contract of an operation: its version and whether a new one is compatible (design §3).

The version is the sha256 of the canonical JSON of the input and output schemas from
``tools/list``. A change is compatible when every call and every result that was valid stays
valid: an optional input field or a result field added. A removed or newly required input field,
a changed type, a removed result field or result schema is incompatible.
"""

import hashlib
import json
from dataclasses import dataclass
from typing import Any


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def contract_version(input_schema: dict[str, Any], output_schema: dict[str, Any] | None) -> str:
    return hashlib.sha256(
        canonical({"input": input_schema, "output": output_schema}).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Change:
    compatible: bool
    reasons: tuple[str, ...]


def _props(schema: dict[str, Any] | None) -> dict[str, Any]:
    return dict((schema or {}).get("properties") or {})


def _required(schema: dict[str, Any] | None) -> set[str]:
    return set((schema or {}).get("required") or [])


def _shape(field: Any) -> Any:
    """What a field accepts, without words that do not change it (title, description)."""
    if not isinstance(field, dict):
        return field
    return {k: _shape(v) for k, v in field.items() if k not in ("title", "description", "examples")}


def compare(
    old_input: dict[str, Any],
    old_output: dict[str, Any] | None,
    new_input: dict[str, Any],
    new_output: dict[str, Any] | None,
) -> Change:
    reasons: list[str] = []
    old_in, new_in = _props(old_input), _props(new_input)
    for name in sorted(set(old_in) - set(new_in)):
        reasons.append(f"input field {name} removed")
    for name in sorted(_required(new_input) - _required(old_input)):
        reasons.append(f"input field {name} became required")
    for name in sorted(set(old_in) & set(new_in)):
        if _shape(old_in[name]) != _shape(new_in[name]):
            reasons.append(f"input field {name} changed its type")
    if old_output is not None and new_output is None:
        reasons.append("result schema removed")
    old_out, new_out = _props(old_output), _props(new_output)
    for name in sorted(set(old_out) - set(new_out)):
        reasons.append(f"result field {name} removed")
    for name in sorted(set(old_out) & set(new_out)):
        if _shape(old_out[name]) != _shape(new_out[name]):
            reasons.append(f"result field {name} changed its type")
    return Change(not reasons, tuple(reasons))


def suggested_effect(annotations: dict[str, Any]) -> str:
    """``readOnlyHint: true`` → ``read``, anything else → ``write``. ``send`` is never suggested:
    MCP annotations do not tell a message to a person from a change of a system."""
    return "read" if annotations.get("readOnlyHint") is True else "write"
