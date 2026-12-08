"""Response shapes for the My Agents screen: Agent, Revision and Execution are shown separately."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict


class SlotOut(BaseModel):
    kind: str
    operations: list[str]
    max_class: str | None
    optional: bool


class CardOut(BaseModel):
    """What the revision needs: its slots (decision 48) and triggers."""

    requires: dict[str, SlotOut]
    triggers: list[str]


class DeploymentOut(BaseModel):
    """The agent's Deployment in a Namespace: status, revision, bindings, check problems."""

    id: uuid.UUID
    namespace: str
    agent: str
    status: str
    revision_policy: str
    revision_no: int
    latest_revision_no: int
    requires: dict[str, SlotOut]
    bindings: dict[str, list[str]]
    problems: list[dict[str, Any]]
    customized: bool
    runtime: str = "native"
    # an external runtime: data_class (the ceiling in force), chosen, runtime_ceiling, runs and
    # uncorrelated (calls without X-Yorath-Run)
    external: dict[str, Any] | None = None


class RevisionOut(BaseModel):
    id: uuid.UUID
    revision_no: int
    path: str
    content_sha256: str
    created_at: datetime
    card: CardOut


class PrincipalOut(BaseModel):
    id: uuid.UUID
    display_name: str
    kind: str


class ExecutionSummary(BaseModel):
    total: int = 0
    by_status: dict[str, int] = {}
    last_at: datetime | None = None


class AgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    display_name: str
    description: str | None
    hosting: str
    mode: str
    enabled: bool
    builtin: bool  # from the distribution, not from agents/custom
    runtime: str
    control_level: str
    owner: PrincipalOut | None
    service_account: PrincipalOut | None
    revision: RevisionOut | None
    executions: ExecutionSummary
    cost_usd: Decimal
    deployment: DeploymentOut | None = None  # in the Namespace of the request


class OutcomeOut(BaseModel):
    kind: str
    status: str
    ref: str | None
    useful: bool | None


class ExecutionOut(BaseModel):
    id: uuid.UUID
    status: str
    trigger: str
    created_at: datetime
    finished_at: datetime | None
    initiated_by: PrincipalOut | None
    effective_principal: PrincipalOut | None
    revision_no: int
    model: str | None
    usage: dict[str, Any] | None
    cost_usd: Decimal | None
    cost_estimated: bool
    max_data_class_seen: str | None
    parent_execution_id: uuid.UUID | None
    outcome: OutcomeOut | None
