"""``/agents``: the agents screen of a Namespace for its ``admin`` (the owner sees every agent):
reading with the Deployment of the Namespace, custom agents. The on/off switch of an agent is the
owner's: it acts on the installation."""

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select

from yorath.control.agents import connected, custom, service
from yorath.control.agents.schemas import AgentOut, ExecutionOut
from yorath.control.identity.deps import Db, JournalDep, Owner
from yorath.control.journal import AuditEventType
from yorath.control.journal.egress import read_report
from yorath.control.model import Agent
from yorath.control.namespaces.scope import NsAdmin, RequestScope

router = APIRouter(prefix="/agents", tags=["agents"])


@router.get("", response_model=list[AgentOut])
async def list_agents(scope: NsAdmin, db: Db):
    return await service.list_agents(db, scope.namespace_id, everyone=scope.is_owner)


@router.get("/options", response_model=custom.AgentOptions)
async def agent_options(scope: NsAdmin, db: Db):
    """Sources and models the Namespace may bind: its own, granted ones."""
    return await custom.options(db, scope.namespace_id)


def _raise(exc: custom.CustomAgentError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})


async def _saved(db: Db, scope: RequestScope, name: str):
    return next(
        a
        for a in await service.list_agents(db, scope.namespace_id, everyone=True)
        if a.name == name
    )


@router.post("", response_model=AgentOut, status_code=201)
async def create_agent(
    data: custom.AgentCreate, scope: NsAdmin, db: Db, journal: JournalDep, request: Request
):
    try:
        await custom.create(
            db, journal, request.app.state.settings.agents_dir, data, scope.user.id,
            scope.namespace_id,
        )  # fmt: skip
    except custom.CustomAgentError as exc:
        raise _raise(exc) from exc
    return await _saved(db, scope, data.name)


@router.put("/{name}", response_model=AgentOut)
async def replace_agent(
    name: str, data: custom.AgentForm, scope: NsAdmin, db: Db, journal: JournalDep,
    request: Request,
):  # fmt: skip
    try:
        await custom.update(
            db, journal, request.app.state.settings.agents_dir, name, data, scope.user.id,
            scope.namespace_id,
        )  # fmt: skip
    except custom.CustomAgentError as exc:
        raise _raise(exc) from exc
    return await _saved(db, scope, name)


@router.get("/{name}/source", response_model=custom.AgentSource)
async def agent_source(name: str, _: NsAdmin, db: Db, request: Request):
    try:
        return await custom.source(db, request.app.state.settings.agents_dir, name)
    except custom.CustomAgentError as exc:
        raise _raise(exc) from exc


class AgentPatch(BaseModel):
    enabled: bool


@router.patch("/{name}", response_model=AgentOut)
async def update_agent(
    name: str, data: AgentPatch, owner: Owner, db: Db, journal: JournalDep, request: Request
):
    agent = await db.scalar(select(Agent).where(Agent.name == name))
    if agent is None:
        raise HTTPException(404, detail="agent_not_found")
    state = request.app.state
    if name in state.manifest.connected_agents:
        # connected agent: disabling revokes its key, enabling connects it again
        try:
            if data.enabled:
                report = read_report(state.settings.host_report_dir)
                await connected.connect(
                    db, journal, state.secrets, state.manifest, report, owner, name,
                    connected.ConnectIn(),
                )  # fmt: skip
            else:
                await connected.disconnect(db, journal, state.secrets, state.manifest, owner, name)
        except connected.ConnectedError as exc:
            raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from exc
        return await _owner_view(db, name)
    agent.enabled = data.enabled
    await db.commit()
    await journal.audit(
        AuditEventType.AGENT_UPDATED,
        actor_principal_id=owner.id,
        agent_id=agent.id,
        details={"agent": name, "enabled": data.enabled},
    )
    return await _owner_view(db, name)


async def _owner_view(db: Db, name: str) -> AgentOut:
    from yorath.control.model import DEFAULT_NAMESPACE_ID

    return next(
        a
        for a in await service.list_agents(db, DEFAULT_NAMESPACE_ID, everyone=True)
        if a.name == name
    )


@router.get("/{name}/executions", response_model=list[ExecutionOut])
async def list_executions(
    name: str, scope: NsAdmin, db: Db, limit: Annotated[int, Query(ge=1, le=200)] = 20
):
    """The agent's latest Executions in the Namespace."""
    agent = await db.scalar(select(Agent).where(Agent.name == name))
    if agent is None:
        raise HTTPException(404, detail="agent_not_found")
    return await service.recent_executions(db, agent, scope.namespace_id, limit)
