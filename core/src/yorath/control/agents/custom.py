"""Custom agents from the panel: the core assembles the header, so permissions can't be typed in.

The file in ``agents/custom`` stays the source of truth (decision 25) and declares slots; saving
makes a new revision and binds the slots of the agent's Deployment in the Namespace of the request
to the chosen sources and models (decision 48).
"""

import os
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import (
    CUSTOM_DIR,
    AgentFileError,
    SyncResult,
    is_builtin_path,
    parse_agent_file,
    sync_one,
)
from yorath.control.deployments import service as deployments
from yorath.control.journal import AuditEventType, Journal
from yorath.control.model import (
    Agent,
    AgentRevision,
    AssetKind,
    Connection,
    DataAsset,
    DataClass,
    GrantKind,
    ModelProvider,
    ModelResource,
    Namespace,
    Operation,
    OperationState,
    ResourceGrant,
    ToolProvider,
)
from yorath.enforcement.namespaces import granted_model_ids

# ask_agent is unavailable: the MVP has a single inter-agent route (§4).
# a data tool needs a source of its kind: its slot is bound to the selected ones
NEEDS_SOURCE = (
    ("search_docs", AssetKind.DOCUMENTS, "document source"),
    ("query_records", AssetKind.RECORDS, "table source"),
)

CUSTOM_TOOLS = {
    "search_docs": "Document search",
    "query_records": "Employee data from tables",
    "web_search": "Web search",
}
# the slot each tool of the form becomes (decision 48)
TOOL_SLOTS = {
    "search_docs": ("docs", {"kind": "data", "operations": ["search", "read"]}),
    "query_records": ("records", {"kind": "data", "operations": ["query"]}),
    "web_search": ("web", {"kind": "tool", "operations": ["web_search"]}),
}
DEFAULT_MODEL = "local/default"
EMBEDDINGS_SUFFIX = "/embeddings"


class CustomAgentError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


class AgentForm(BaseModel):
    description: str = Field(default="", max_length=500)
    instructions: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)
    ]
    data: list[uuid.UUID] = []  # sources of the Namespace or granted to it, by id
    tools: list[str] = []
    models: list[str] = []
    api: bool = False  # api trigger: call with an API key narrowed to the agent (change agent-api)


class AgentCreate(AgentForm):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,98}$")


class AgentSource(BaseModel):
    name: str
    path: str
    builtin: bool
    text: str
    instructions: str


class ToolOption(BaseModel):
    name: str
    description: str


class AssetOption(BaseModel):
    id: uuid.UUID
    name: str
    data_class: str
    kind: str
    namespace: str  # the Namespace it lives in: another one for a granted source
    granted: bool


class ModelOption(BaseModel):
    name: str
    model_id: str
    external: bool


class OperationOption(BaseModel):
    """A catalog operation a slot of kind ``tool`` may be bound to (callable now)."""

    ref: str  # <provider>.<operation>
    provider: str
    name: str
    effect: str
    requires_connection: bool


class ConnectionOption(BaseModel):
    """A Connection of the Namespace: a channel slot, or a tool slot whose provider needs one."""

    id: uuid.UUID
    name: str
    provider: str
    allowed_operations: list[str]
    enabled: bool


class AgentOptions(BaseModel):
    tools: list[ToolOption]
    assets: list[AssetOption]
    models: list[ModelOption]
    operations: list[OperationOption]
    connections: list[ConnectionOption]


async def _chat_models(session: AsyncSession, namespace_id: uuid.UUID) -> list[ModelResource]:
    """Enabled chat models granted to the Namespace."""
    granted = await granted_model_ids(session, namespace_id)
    rows = (
        await session.scalars(
            select(ModelResource)
            .where(ModelResource.enabled.is_(True))
            .order_by(ModelResource.name)
        )
    ).all()
    return [m for m in rows if m.id in granted and not m.name.endswith(EMBEDDINGS_SUFFIX)]


async def _assets(session: AsyncSession, namespace_id: uuid.UUID) -> list[AssetOption]:
    """Enabled sources of the Namespace and the ones a live grant gives it."""
    granted = (
        await session.scalars(
            select(ResourceGrant.resource_id).where(
                ResourceGrant.resource_kind == GrantKind.DATA_ASSET,
                ResourceGrant.to_namespace_id == namespace_id,
                ResourceGrant.revoked_at.is_(None),
            )
        )
    ).all()
    rows = (
        await session.execute(
            select(DataAsset, Namespace.name)
            .join(Namespace, Namespace.id == DataAsset.namespace_id)
            .where(
                DataAsset.enabled.is_(True),
                or_(DataAsset.namespace_id == namespace_id, DataAsset.id.in_(granted)),
            )
            .order_by(DataAsset.namespace_id != namespace_id, DataAsset.name)
        )
    ).all()
    return [
        AssetOption(
            id=a.id, name=a.name, data_class=a.data_class.value, kind=a.kind.value,
            namespace=ns, granted=a.namespace_id != namespace_id,
        )
        for a, ns in rows
    ]  # fmt: skip


async def options(session: AsyncSession, namespace_id: uuid.UUID) -> AgentOptions:
    return AgentOptions(
        tools=[ToolOption(name=n, description=d) for n, d in CUSTOM_TOOLS.items()],
        assets=await _assets(session, namespace_id),
        models=[
            ModelOption(
                name=m.name, model_id=m.model_id, external=m.provider is not ModelProvider.OLLAMA
            )
            for m in await _chat_models(session, namespace_id)
        ],
        operations=await _operations(session),
        connections=[
            ConnectionOption(
                id=c.id,
                name=c.name,
                provider=p,
                allowed_operations=list(c.allowed_operations),
                enabled=c.enabled,
            )
            for c, p in (
                await session.execute(
                    select(Connection, ToolProvider.name)
                    .join(ToolProvider, ToolProvider.id == Connection.provider_id)
                    .where(Connection.namespace_id == namespace_id)
                    .order_by(Connection.name)
                )
            ).all()
        ],
    )


async def _operations(session: AsyncSession) -> list[OperationOption]:
    """Operations a tool slot may take: callable now and offered as a tool, or the built-in
    ``github`` of the sandbox."""
    rows = await session.execute(
        select(Operation, ToolProvider)
        .join(ToolProvider, ToolProvider.id == Operation.provider_id)
        .where(
            ToolProvider.enabled.is_(True),
            Operation.enabled.is_(True),
            Operation.state == OperationState.CONFIRMED,
        )
        .order_by(ToolProvider.created_at, Operation.name)
    )
    return [
        OperationOption(
            ref=f"{p.name}.{o.name}",
            provider=p.name,
            name=o.name,
            effect=o.effect.value,
            requires_connection=p.requires_connection,
        )
        for o, p in rows.all()
    ]


async def _render(
    session: AsyncSession, namespace_id: uuid.UUID, name: str, form: AgentForm
) -> tuple[str, dict[str, list[str]]]:
    """Validates the form fields, builds the md file text with slots and the bindings of its
    Deployment in the Namespace."""
    if unknown := sorted(set(form.tools) - set(CUSTOM_TOOLS)):
        raise CustomAgentError(422, "tool_not_allowed", f"tool is not available: {unknown[0]}")
    assets = {a.id: a for a in await _assets(session, namespace_id)}
    if unknown_ids := [a for a in form.data if a not in assets]:
        # a source of another Namespace without a grant answers like a missing one
        raise CustomAgentError(422, "asset_not_found", f"no such source: {unknown_ids[0]}")
    chosen_assets = [assets[a] for a in dict.fromkeys(form.data)]
    kinds = {a.kind for a in chosen_assets}
    for tool, kind, what in NEEDS_SOURCE:
        if tool in form.tools and kind.value not in kinds:
            raise CustomAgentError(
                422,
                "source_required",
                f"{tool} searches only the selected sources: select at least one {what}",
            )
    for tool, kind, what in NEEDS_SOURCE:
        if tool not in form.tools and kind.value in kinds:
            raise CustomAgentError(
                422, "tool_required", f"a {what} is read only by {tool}: select the tool"
            )
    available = {m.name for m in await _chat_models(session, namespace_id)}
    chosen = form.models or [DEFAULT_MODEL]
    if unknown := sorted(set(chosen) - available):
        raise CustomAgentError(422, "model_not_found", f"no such model: {unknown[0]}")
    ceiling = max(
        [DataClass.INTERNAL, *(DataClass(a.data_class) for a in chosen_assets)],
        key=lambda c: c.rank,
    )
    requires: dict[str, dict] = {}
    bindings: dict[str, list[str]] = {}
    for tool in form.tools:
        slot, spec = TOOL_SLOTS[tool]
        requires[slot] = (
            {**spec, "max_class": ceiling.value} if spec["kind"] == "data" else dict(spec)
        )
    for tool, kind, _ in NEEDS_SOURCE:
        if tool in form.tools:
            bindings[TOOL_SLOTS[tool][0]] = [str(a.id) for a in chosen_assets if a.kind == kind]
    if "web_search" in form.tools:
        bindings["web"] = ["yorath.web_search"]
    requires["model"] = {"kind": "model", "max_class": ceiling.value}
    default = DEFAULT_MODEL if DEFAULT_MODEL in chosen else chosen[0]
    bindings["model"] = [default, *[m for m in chosen if m != default]]
    front = {
        "name": name,
        "description": form.description.strip(),
        "runtime": "native",
        "mode": "delegated",
        "requires": requires,
        "triggers": ["chat", "api"] if form.api else ["chat"],
    }
    head = yaml.safe_dump(front, allow_unicode=True, sort_keys=False)
    return f"---\n{head}---\n{form.instructions}\n", bindings


def _write(path: Path, text: str) -> None:
    """Atomic replace: the agent never reads half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _restore(path: Path, previous: str | None) -> None:
    if previous is None:
        path.unlink(missing_ok=True)
    else:
        _write(path, previous)


async def _save(
    session: AsyncSession,
    base: Path,
    path: Path,
    text: str,
    previous: str | None,
    deploy: Callable[[], Awaitable[None]],
) -> SyncResult:
    """The file and the database are not one transaction, so the file rollback is explicit.
    ``deploy`` binds the Deployment before the single commit: a refusal leaves no Deployment."""
    _write(path, text)
    try:
        result = await sync_one(session, path, parse_agent_file(path), base, follow=False)
        await deploy()
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        _restore(path, previous)
        raise CustomAgentError(409, "agent_exists", "agent name is taken") from exc
    except AgentFileError as exc:
        await session.rollback()
        _restore(path, previous)
        raise CustomAgentError(422, "agent_invalid", str(exc)) from exc
    except deployments.DeploymentError as exc:
        await session.rollback()
        _restore(path, previous)
        raise CustomAgentError(exc.status, exc.code, str(exc)) from exc
    except BaseException:
        await session.rollback()
        _restore(path, previous)
        raise
    return result


async def _agent(session: AsyncSession, name: str) -> Agent:
    agent = await session.scalar(select(Agent).where(Agent.name == name))
    if agent is None:
        raise CustomAgentError(404, "agent_not_found", f"agent {name} does not exist")
    return agent


async def _latest(session: AsyncSession, agent: Agent) -> AgentRevision:
    rev = await session.scalar(
        select(AgentRevision)
        .where(AgentRevision.agent_id == agent.id)
        .order_by(AgentRevision.revision_no.desc())
        .limit(1)
    )
    if rev is None:
        raise CustomAgentError(404, "agent_not_found", f"agent {agent.name} has no revision")
    return rev


def is_builtin(rev: AgentRevision) -> bool:
    return is_builtin_path(rev.path)


async def _audit(
    session: AsyncSession,
    journal: Journal,
    kind: AuditEventType,
    name: str,
    result: SyncResult,
    owner_id: uuid.UUID,
    namespace_id: uuid.UUID,
) -> None:
    agent = await _agent(session, name)
    rev = await _latest(session, agent)
    await journal.audit(
        kind,
        namespace_id=namespace_id,
        actor_principal_id=owner_id,
        agent_id=agent.id,
        details={"agent": name, "revision": result.revision_no, "sha256": rev.content_sha256},
    )


async def create(
    session: AsyncSession,
    journal: Journal,
    base: Path,
    form: AgentCreate,
    owner_id: uuid.UUID,
    namespace_id: uuid.UUID,
) -> None:
    """The file in ``agents/custom``, its first revision and an active Deployment in the
    Namespace bound to the chosen sources and models."""
    if await session.scalar(select(Agent.id).where(Agent.name == form.name)):
        raise CustomAgentError(409, "agent_exists", f"agent {form.name} already exists")
    text, bindings = await _render(session, namespace_id, form.name, form)
    path = base / CUSTOM_DIR / f"{form.name}.md"

    async def deploy() -> None:
        deployment = await deployments.create(session, namespace_id, owner_id, form.name, bindings)
        await deployments.activate(session, deployment, owner_id)

    result = await _save(session, base, path, text, None, deploy)
    agent = await _agent(session, form.name)
    agent.owner_id = owner_id
    await session.commit()
    await _audit(
        session, journal, AuditEventType.AGENT_CREATED, form.name, result, owner_id, namespace_id
    )


async def update(
    session: AsyncSession,
    journal: Journal,
    base: Path,
    name: str,
    form: AgentForm,
    owner_id: uuid.UUID,
    namespace_id: uuid.UUID,
) -> None:
    """A new revision; the Deployment of this Namespace gets the form's bindings, the others
    follow the revision as their policy says."""
    agent = await _agent(session, name)
    rev = await _latest(session, agent)
    if is_builtin(rev):
        raise CustomAgentError(
            403, "builtin_agent", "a built-in agent cannot be changed from the panel"
        )
    text, bindings = await _render(session, namespace_id, name, form)
    path = base / rev.path
    previous = path.read_text(encoding="utf-8") if path.is_file() else None

    async def deploy() -> None:
        revision = await _latest(session, agent)
        here = await deployments.deployment_of(session, agent.id, namespace_id)
        if here is None:
            here = await deployments.create(session, namespace_id, owner_id, name, bindings)
            await deployments.activate(session, here, owner_id)
        else:
            stale: dict[str, list[str]] = {
                s: [] for s in await deployments.binding_names(session, here)
            }
            here.agent_revision_id = revision.id
            await deployments.set_bindings(session, here, owner_id, {**stale, **bindings})
        await deployments.follow_revision(session, revision)

    result = await _save(session, base, path, text, previous, deploy)
    await _audit(
        session, journal, AuditEventType.AGENT_UPDATED, name, result, owner_id, namespace_id
    )


async def source(session: AsyncSession, base: Path, name: str) -> AgentSource:
    rev = await _latest(session, await _agent(session, name))
    path = base / rev.path
    if not path.is_file():
        raise CustomAgentError(404, "agent_file_missing", f"file {rev.path} not found")
    try:
        instructions = parse_agent_file(path).body.strip()
    except AgentFileError:
        instructions = ""
    return AgentSource(
        name=name,
        path=rev.path,
        builtin=is_builtin(rev),
        text=path.read_text(encoding="utf-8"),
        instructions=instructions,
    )
