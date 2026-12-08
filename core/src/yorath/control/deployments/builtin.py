"""Deployments of the built-in agents in ``default`` from ``agents/deployments.yaml``.

The sync creates a missing Deployment and keeps the file's bindings by name on it
(``settings.distribution``); ``fill_distribution`` binds the named resources that exist now and
activates the Deployment once its check passes. It runs again when a resource appears (a model is
registered, the owner's setup creates ``team-docs``, the HR demo set is enabled), so a fresh
installation ends with active built-in agents. A Deployment an admin has changed
(``customized_at``) is never filled in again.
"""

from contextlib import suppress
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import AgentFileError
from yorath.control.deployments import service
from yorath.control.deployments.bindings import LOCAL_ANY
from yorath.control.model import (
    DEFAULT_NAMESPACE,
    Agent,
    AgentRevision,
    Deployment,
    DeploymentStatus,
    Namespace,
)

FILE = "deployments.yaml"
MODEL_API = "model-api"
SETTING = "distribution"  # Deployment.settings key: {slot: [names]} from the file


class DistributionFile(BaseModel):
    namespace: str = DEFAULT_NAMESPACE
    deployments: dict[str, dict[str, list[str]]] = {}


def read_file(directory: Path) -> DistributionFile:
    path = directory / FILE
    if not path.is_file():
        return DistributionFile()
    try:
        return DistributionFile.model_validate(yaml.safe_load(path.read_text("utf-8")) or {})
    except (yaml.YAMLError, ValueError) as exc:
        raise AgentFileError(path, str(exc)) from exc


async def apply_distribution(session: AsyncSession, directory: Path) -> None:
    """Creates the missing built-in Deployments and fills in the ones nobody has changed."""
    spec = read_file(directory)
    namespace = await session.scalar(select(Namespace).where(Namespace.name == spec.namespace))
    if namespace is None:
        raise AgentFileError(directory / FILE, f"no Namespace {spec.namespace}")
    for name, slots in spec.deployments.items():
        agent = await session.scalar(select(Agent).where(Agent.name == name))
        if agent is None:
            raise AgentFileError(directory / FILE, f"no agent {name}")
        deployment = await service.deployment_of(session, agent.id, namespace.id)
        if deployment is None:
            deployment = await service.create(
                session, namespace.id, None, name, {}, customized=False
            )
        if deployment.customized_at is None:
            deployment.settings = {**(deployment.settings or {}), SETTING: slots}
    await session.flush()
    for other in (await session.scalars(select(Namespace).order_by(Namespace.created_at))).all():
        await ensure_model_api(session, other)  # Namespaces made before the endpoint was theirs
    await fill_distribution(session)


async def ensure_model_api(session: AsyncSession, namespace: Namespace) -> None:
    """The Deployment of ``model-api`` in a Namespace, so an API key issued there calls the
    models granted to it. It binds every local model by name; which model a call really gets is
    decided by the grants of the Namespace and the models of the key. Nothing happens when the
    agent or the cluster is not there yet (before ``bootstrap``) or the Deployment exists."""
    agent = await session.scalar(select(Agent).where(Agent.name == MODEL_API))
    if agent is None or await service.deployment_of(session, agent.id, namespace.id) is not None:
        return
    try:
        deployment = await service.create(
            session, namespace.id, None, MODEL_API, {"model": [LOCAL_ANY]}, customized=False
        )
        await service.activate(session, deployment, None)
    except service.DeploymentError:
        return  # no cluster yet, or the check is not empty: the next bootstrap tries again


async def fill_distribution(session: AsyncSession) -> None:
    """Binds the named resources that exist now; activates a draft whose check passes. Commits."""
    rows = (
        await session.scalars(
            select(Deployment)
            .where(Deployment.customized_at.is_(None))
            .order_by(Deployment.created_at)
        )
    ).all()
    for deployment in rows:
        wanted: dict[str, list[str]] = (deployment.settings or {}).get(SETTING) or {}
        if not wanted:
            continue
        revision = await session.get(AgentRevision, deployment.agent_revision_id)
        assert revision is not None
        try:
            card = service.card_of(revision)
        except ValueError:
            continue
        present: dict[str, list[str]] = {}
        for slot, refs in wanted.items():
            spec = card.requires.get(slot)
            if spec is None:
                continue
            present[slot] = [
                ref for ref in refs
                if await service.resolve_ref(session, deployment.namespace_id, slot, spec, ref)
            ]  # fmt: skip
        if {k: v for k, v in present.items() if v} != await _current(session, deployment):
            await service.set_bindings(session, deployment, None, present, customized=False)
        if deployment.status is DeploymentStatus.DRAFT:
            # stays a draft until the missing resource appears
            with suppress(service.DeploymentError):
                await service.activate(session, deployment, None)
        else:
            await service.refresh(session, deployment)
    await session.commit()


async def _current(session: AsyncSession, deployment: Deployment) -> dict[str, Any]:
    names = await service.binding_names(session, deployment)
    return {slot: refs for slot, refs in names.items()}
