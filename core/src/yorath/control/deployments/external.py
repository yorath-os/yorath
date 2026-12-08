"""Class ceiling of an external runtime (decision 50).

A workflow on Dify or another runtime outside Yorath gets what its Deployment key reads, and Yorath
does not see where it goes next. So a Deployment on such a runtime has a ceiling: the
``external_data_class`` its admin sets, never above the ceiling of its Runtime Type that the owner
sets. A source or a Connection above the ceiling does not activate; a passage or a document above
it is withheld at the call.

The workflow also builds its own prompts, and the correlation header is no security boundary, so a
model call by the key is checked as if it carried the highest class the Deployment can read: the
``max_class`` of its data slots and the class of its Connections, capped by the ceiling.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import EXTERNAL_RUNTIMES, AgentCard, SlotKind
from yorath.control.model import (
    BindingKind,
    Connection,
    DataClass,
    Deployment,
    DeploymentBinding,
    RuntimeType,
)

# a Runtime Type the owner has not set lets out at most this
DEFAULT_RUNTIME_CEILING = DataClass.INTERNAL


def lower(a: DataClass, b: DataClass) -> DataClass:
    return a if a.rank <= b.rank else b


def higher(a: DataClass | None, b: DataClass | None) -> DataClass | None:
    if a is None:
        return b
    if b is None:
        return a
    return a if a.rank >= b.rank else b


async def runtime_type_ceiling(session: AsyncSession, runtime: str) -> DataClass:
    found = await session.scalar(
        select(RuntimeType.max_data_class)
        .where(RuntimeType.name == runtime)
        .execution_options(populate_existing=True)
    )
    return found or DEFAULT_RUNTIME_CEILING


async def ceiling_of(
    session: AsyncSession, deployment: Deployment, card: AgentCard
) -> DataClass | None:
    """The highest class the runtime of the Deployment may receive; ``None`` for a runtime Yorath
    runs itself."""
    if card.runtime not in EXTERNAL_RUNTIMES:
        return None
    runtime = await runtime_type_ceiling(session, card.runtime)
    chosen = deployment.external_data_class or runtime
    return lower(chosen, runtime)


async def connection_classes(
    session: AsyncSession, deployment_id: uuid.UUID, namespace_id: uuid.UUID
) -> dict[str, DataClass]:
    """{slot: class} of the Connections bound to the Deployment in its own Namespace."""
    rows = await session.execute(
        select(DeploymentBinding.slot, Connection.data_class)
        .join(Connection, Connection.id == DeploymentBinding.resource_id)
        .where(
            DeploymentBinding.deployment_id == deployment_id,
            DeploymentBinding.resource_kind == BindingKind.CONNECTION,
            Connection.namespace_id == namespace_id,
        )
        .execution_options(populate_existing=True)
    )
    return {slot: cls for slot, cls in rows.all()}


def model_context_class(
    card: AgentCard, ceiling: DataClass, connections: dict[str, DataClass]
) -> DataClass:
    """The class a model call by the Deployment key is checked with: what the Deployment can
    read through its data slots and Connections, capped by the runtime ceiling."""
    readable: DataClass | None = None
    for name, spec in card.requires.items():
        if spec.kind is SlotKind.DATA:
            readable = higher(readable, spec.ceiling)
        elif name in connections:
            readable = higher(readable, connections[name])
    return lower(readable or DataClass.PUBLIC, ceiling)
