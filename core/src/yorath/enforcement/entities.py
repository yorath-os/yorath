"""Cedar entities from database rows. Agent, Model, Tool, Slot are addressed by name; User,
ServiceAccount, DataAsset, Record by UUID. A record's class is denormalized (Cedar does not walk
parents)."""

import uuid
from typing import Any

from yorath.control.deployments.bindings import Bindings, BoundSlot
from yorath.control.model import (
    Agent,
    DataAsset,
    DataClass,
    ModelResource,
    Principal,
    PrincipalKind,
    ServiceAccount,
    User,
)
from yorath.enforcement.pdp import EntityRef
from yorath.enforcement.schema import NAMESPACE


def _uid(type_: str, id_: Any) -> dict[str, str]:
    return {"type": f"{NAMESPACE}::{type_}", "id": str(id_)}


def _ref(type_: str, id_: Any) -> dict[str, Any]:
    return {"__entity": _uid(type_, id_)}


def _entity(
    type_: str, id_: Any, attrs: dict[str, Any], parents: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    return {"uid": _uid(type_, id_), "attrs": attrs, "parents": parents or []}


def principal_ref(principal: Principal) -> EntityRef:
    kind = "User" if principal.kind is PrincipalKind.USER else "ServiceAccount"
    return EntityRef(type=kind, id=str(principal.id))


def user_entity(user: User, namespace_roles: frozenset[str]) -> dict[str, Any]:
    """``namespace_roles``: the user's roles in the Namespace of the run (decision 47)."""
    attrs: dict[str, Any] = {
        "role": user.role,
        "namespace_roles": sorted(namespace_roles),
        "department": user.department or "",
        "assigned_departments": list(user.attributes.get("assigned_departments", [])),
    }
    if user.manager_id:
        attrs["manager"] = _ref("User", user.manager_id)
    return _entity("User", user.id, attrs)


def service_account_entity(account: ServiceAccount, agent_name: str) -> dict[str, Any]:
    return _entity(
        "ServiceAccount",
        account.id,
        {"agent": _ref("Agent", agent_name), "owner": _ref("User", account.owner_user_id)},
    )


def agent_entity(agent: Agent, bindings: Bindings) -> dict[str, Any]:
    """What the agent may use in this run: the tools and recipients of its bound slots and the
    class ceiling of its slots (decision 48), never a list from its file."""
    return _entity(
        "Agent",
        agent.name,
        {
            "name": agent.name,
            "mode": agent.mode.value,
            "max_class": bindings.ceiling.rank,
            "allowed_agents": [_ref("Agent", a) for a in bindings.agents],
            "allowed_tools": bindings.tool_names(),
        },
    )


def slot_ref(slot: BoundSlot) -> dict[str, Any]:
    return _ref("Slot", slot.name)


def slot_entity(slot: BoundSlot) -> dict[str, Any]:
    """The slot of a data call: its ceiling and the sources the Deployment bound to it."""
    return _entity(
        "Slot",
        slot.name,
        {
            "name": slot.name,
            "max_class": slot.spec.ceiling.rank,
            "bound": [_ref("DataAsset", a) for a in slot.assets],
        },
    )


def data_asset_entity(asset: DataAsset) -> dict[str, Any]:
    """A source by its id: the same name may live in two Namespaces."""
    rules = asset.access_rules or {}
    attrs: dict[str, Any] = {
        "class": asset.data_class.rank,
        "kind": asset.kind.value,
        "allowed_roles": list(rules.get("roles", [])),
        "allowed_departments": list(rules.get("departments", [])),
    }
    if asset.owner_id:
        attrs["owner"] = _ref("User", asset.owner_id)
    return _entity("DataAsset", asset.id, attrs)


def data_asset_ref(asset: DataAsset) -> EntityRef:
    return EntityRef(type="DataAsset", id=str(asset.id))


def record_entity(
    asset_id: uuid.UUID,
    record_id: str | uuid.UUID,
    data_class: DataClass,
    *,
    employee_id: uuid.UUID | None = None,
    department: str | None = None,
    manager_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    attrs: dict[str, Any] = {"class": data_class.rank}
    if employee_id:
        attrs["employee"] = _ref("User", employee_id)
    if department is not None:
        attrs["department"] = department
    if manager_id:
        attrs["manager"] = _ref("User", manager_id)
    return _entity("Record", record_id, attrs, parents=[_uid("DataAsset", asset_id)])


def model_entity(model: ModelResource) -> dict[str, Any]:
    ranks = [DataClass(c).rank for c in model.allowed_data_classes]
    return _entity(
        "Model",
        model.name,
        {"max_class": max(ranks) if ranks else -1, "provider": model.provider.value},
    )


def tool_entity(
    name: str,
    max_class: DataClass = DataClass.RESTRICTED,
    *,
    effect: str = "read",
    operation: str | None = None,
    provider: str = "yorath",
) -> dict[str, Any]:
    """A tool the model calls, by the name it sees: the catalog operation behind it
    (``<provider>.<name>``), its provider and kind of effect (``read | write | send``) let a policy
    tell a note from a message to a person (decision 49)."""
    return _entity(
        "Tool",
        name,
        {
            "name": name,
            "max_class": max_class.rank,
            "effect": effect,
            "operation": operation or f"{provider}.{name}",
            "provider": provider,
        },
    )
