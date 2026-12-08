"""The model an agent uses: the first model bound to the ``model`` slot of its Deployment
(decision 48; the choice itself came with change field-fixes-0-7).

``chosen`` lists the agents of ``default`` whose Deployment names another default model than
``local/default`` (the pointer that follows a failover); a connected agent gets that name in its
own configuration. ``set_agent_model`` changes the binding for ``yorath agent model``; the panel
changes it through the Deployment bindings.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.deployments import service as deployments
from yorath.control.model import (
    DEFAULT_NAMESPACE_ID,
    Agent,
    AgentRevision,
    Deployment,
    ModelResource,
)
from yorath.distribution.manifest import Manifest

DEFAULT_MODEL = "local/default"


class ModelChoiceError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


async def default_model(session: AsyncSession, deployment: Deployment) -> str | None:
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    try:
        card = deployments.card_of(revision)
    except ValueError:
        return None
    return (await deployments.bindings_of(session, deployment, card)).default_model


async def chosen(session: AsyncSession) -> dict[str, str]:
    """{agent: model} for the Deployments of ``default`` bound to another model than
    ``local/default`` first."""
    rows = (
        await session.execute(
            select(Agent.name, Deployment)
            .join(Deployment, Deployment.agent_id == Agent.id)
            .where(Deployment.namespace_id == DEFAULT_NAMESPACE_ID)
        )
    ).all()
    out: dict[str, str] = {}
    for name, deployment in rows:
        model = await default_model(session, deployment)
        if model and model != DEFAULT_MODEL:
            out[name] = model
    return out


async def agent_model(session: AsyncSession, name: str) -> str | None:
    """The default model of the agent's Deployment in ``default``; None without one."""
    agent = await session.scalar(select(Agent).where(Agent.name == name))
    deployment = (
        await deployments.deployment_of(session, agent.id, DEFAULT_NAMESPACE_ID) if agent else None
    )
    return await default_model(session, deployment) if deployment else None


async def check_window(session: AsyncSession, manifest: Manifest, agent: str, model: str) -> None:
    """A connected agent needs a context window of its minimum: a smaller model is refused."""
    spec = manifest.connected_agents.get(agent)
    if spec is None:
        return
    window = await session.scalar(
        select(ModelResource.context_length).where(ModelResource.name == model)
    )
    if window is not None and window < spec.min_context:
        raise ModelChoiceError(
            409, "context_too_small",
            f"{agent} needs a context window of {spec.min_context:,} tokens, "
            f"the model has {window:,}",
        )  # fmt: skip


async def set_agent_model(
    session: AsyncSession, manifest: Manifest, actor_id: uuid.UUID | None, name: str,
    model: str | None,
) -> str:  # fmt: skip
    """Puts ``model`` (``local/default`` for None) first in the ``model`` slot binding of the
    agent's Deployment in ``default``; the other bound models stay after it."""
    agent = await session.scalar(select(Agent).where(Agent.name == name))
    deployment = (
        await deployments.deployment_of(session, agent.id, DEFAULT_NAMESPACE_ID) if agent else None
    )
    if agent is None or deployment is None:
        raise ModelChoiceError(404, "agent_not_found", f"agent {name} is not deployed in default")
    wanted = model or DEFAULT_MODEL
    row = await session.scalar(
        select(ModelResource).where(
            ModelResource.name == wanted,
            ModelResource.enabled.is_(True),
            ModelResource.name != "local/embeddings",
        )
    )
    if row is None:
        raise ModelChoiceError(422, "unknown_model", f"no chat model {wanted} in the catalog")
    await check_window(session, manifest, name, wanted)
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None
    card = deployments.card_of(revision)
    slot = card.model_slot
    if slot is None:
        raise ModelChoiceError(409, "no_model_slot", f"agent {name} declares no model slot")
    names = (await deployments.binding_names(session, deployment)).get(slot, [])
    try:
        await deployments.set_bindings(
            session, deployment, actor_id, {slot: [wanted, *[n for n in names if n != wanted]]}
        )
    except deployments.DeploymentError as exc:
        raise ModelChoiceError(exc.status, exc.code, str(exc)) from exc
    await session.commit()
    return wanted
