"""PDP contract and the Cedar implementation (cedarpy). Schema and policy set are parsed once."""

import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import cedarpy
from pydantic import BaseModel, Field

from yorath.enforcement.schema import CEDAR_SCHEMA, NAMESPACE


class EntityRef(BaseModel):
    type: str = Field(description="type without namespace: User, Agent, DataAsset …")
    id: str

    def cedar(self) -> str:
        return f'{NAMESPACE}::{self.type}::"{self.id}"'

    def json_ref(self) -> dict[str, Any]:
        return {"__entity": {"type": f"{NAMESPACE}::{self.type}", "id": self.id}}


class AuthzRequest(BaseModel):
    namespace_id: uuid.UUID = Field(description="whose policy set decides: the run's Namespace")
    principal: EntityRef
    action: str
    resource: EntityRef
    context: dict[str, Any] = {}

    @classmethod
    def build(
        cls,
        principal: EntityRef,
        action: str,
        resource: EntityRef,
        *,
        namespace_id: uuid.UUID,
        agent: str,
        context_class: int,
        **extra: Any,
    ) -> AuthzRequest:
        ctx = {
            "agent": EntityRef(type="Agent", id=agent).json_ref(),
            "context_class": context_class,
        }
        return cls(
            namespace_id=namespace_id,
            principal=principal,
            action=action,
            resource=resource,
            context={**ctx, **extra},
        )


class Decision(BaseModel):
    allowed: bool
    reasons: list[str] = Field(default_factory=list, description="@id of the matching policies")
    deny_by_default: bool = False
    errors: list[str] = Field(default_factory=list)

    @property
    def reason_text(self) -> str:
        if self.allowed:
            return "allowed by policy " + ", ".join(self.reasons)
        if self.deny_by_default:
            return "no permitting policy"
        return "denied by policy " + ", ".join(self.reasons)


class PolicyDecisionPoint(Protocol):
    def authorize(self, request: AuthzRequest, entities: list[dict[str, Any]]) -> Decision: ...

    def load(self, namespace_id: uuid.UUID, policies_text: str) -> None: ...


class PolicyValidationError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


class _Loaded:
    def __init__(self, text: str, policy_set: cedarpy.PolicySet, ids: dict[str, str]) -> None:
        self.text, self.policy_set, self.ids = text, policy_set, ids


class CedarPDP:
    """Embedded Cedar, one policy set per Namespace (decision 47): a Namespace's policies apply
    only to its runs. Validated against the schema on load; an invalid set is not applied."""

    def __init__(self) -> None:
        self._schema = cedarpy.Schema.from_json_str(json.dumps(CEDAR_SCHEMA))
        self._sets: dict[uuid.UUID, _Loaded] = {}
        # the stored policy text of a Namespace this process has not loaded (None: no such
        # Namespace); set by the application
        self.source: Callable[[uuid.UUID], Awaitable[str | None]] | None = None

    async def ensure(self, namespace_id: uuid.UUID) -> None:
        """Loads the set of a Namespace created by another process (the CLI, another core)
        since the start. A Namespace that does not exist stays unloaded: ``authorize`` fails."""
        if namespace_id in self._sets or self.source is None:
            return
        text = await self.source(namespace_id)
        if text is not None:
            self.load(namespace_id, text)

    def policies_text(self, namespace_id: uuid.UUID) -> str:
        loaded = self._sets.get(namespace_id)
        return loaded.text if loaded else ""

    @staticmethod
    def validate(policies_text: str) -> list[str]:
        """Parse and validation errors; an empty list means the set is valid."""
        try:
            cedarpy.PolicySet.from_str(policies_text)
        except ValueError as exc:
            return [f"syntax: {exc}"]
        result = cedarpy.validate_policies(policies_text, CEDAR_SCHEMA)
        if result.validation_passed:
            return []
        return [f"{e.policy_id}: {e.error}" for e in result.errors]

    def load(self, namespace_id: uuid.UUID, policies_text: str) -> None:
        errors = self.validate(policies_text) if policies_text.strip() else []
        if errors:
            raise PolicyValidationError(errors)
        ids: dict[str, str] = {}
        if policies_text.strip():
            parsed = json.loads(cedarpy.policies_to_json_str(policies_text))
            ids = {
                pid: body.get("annotations", {}).get("id", pid)
                for pid, body in parsed.get("staticPolicies", {}).items()
            }
        self._sets[namespace_id] = _Loaded(
            policies_text, cedarpy.PolicySet.from_str(policies_text), ids
        )

    def authorize(self, request: AuthzRequest, entities: list[dict[str, Any]]) -> Decision:
        loaded = self._sets.get(request.namespace_id)
        if loaded is None:
            raise RuntimeError(f"policy set of Namespace {request.namespace_id} is not loaded")
        ents = cedarpy.Entities.from_json_str(json.dumps(entities), self._schema)
        result = cedarpy.is_authorized(
            {
                "principal": request.principal.cedar(),
                "action": f'{NAMESPACE}::Action::"{request.action}"',
                "resource": request.resource.cedar(),
                "context": request.context,
            },
            loaded.policy_set,
            ents,
            self._schema,
        )
        reasons = sorted(loaded.ids.get(r, r) for r in result.diagnostics.reasons)
        return Decision(
            allowed=result.allowed,
            reasons=reasons,
            deny_by_default=not result.allowed and not reasons,
            errors=[str(e) for e in result.diagnostics.errors],
        )
