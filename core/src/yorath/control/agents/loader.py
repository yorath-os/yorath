"""md agent (§5) → ``AgentCard`` → Agent + Agent Revision by the content sha256.

The file is the source of truth; the database keeps the path, hash and parsed header.
The body is not stored.
"""

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.model import (
    Agent,
    AgentMode,
    AgentRevision,
    DataClass,
    Hosting,
    RuntimeType,
)

# Custom agents: a volume inside the agents directory, so rev.path stays relative.
CUSTOM_DIR = "custom"
# Connected agents (change connected-agents): cards in the image, disabled until connected
CONNECTED_DIR = "connected"
CONNECTED_RUNTIMES = frozenset({"openclaw", "hermes"})
# a workflow outside Yorath that calls the operations of its Deployment with a Deployment key
# (decision 50): Yorath runs nothing of it and sees only those calls
EXTERNAL_RUNTIMES = frozenset({"dify", "external"})
SLOT_NAME = r"^[a-z][a-z0-9_]*$"


def is_builtin_path(path: str) -> bool:
    """A built-in agent lives in the image, a custom one in ``agents/custom`` on the volume."""
    return not path.startswith(f"{CUSTOM_DIR}/")


# header fields replaced by slots (decision 48): a file with one of them is refused
REMOVED_FIELDS = ("tools", "data", "model", "models", "max_data_class")


class SlotKind(StrEnum):
    DATA = "data"  # one or more Data Assets of the Namespace (own or granted)
    MODEL = (
        "model"  # one or more Model Resources granted to the Namespace; the first is the default
    )
    AGENT = "agent"  # agents with an active Deployment in the same Namespace
    TOOL = "tool"  # operations of the tool catalog, with a Connection when the provider needs one
    CHANNEL = "channel"  # one Connection of the Namespace: a mailbox, a queue, an account


# what a data slot may ask of its sources; each operation is one tool of the Gateway
DATA_OPERATIONS = ("search", "read", "query")


class SlotSpec(BaseModel):
    """What the agent needs, not which resource: the Deployment binds the slot (decision 48)."""

    model_config = ConfigDict(extra="forbid")

    kind: SlotKind
    operations: list[str] = []
    max_class: DataClass | None = None
    optional: bool = False

    @model_validator(mode="after")
    def _operations_fit_kind(self) -> SlotSpec:
        if self.kind is SlotKind.DATA:
            unknown = [o for o in self.operations if o not in DATA_OPERATIONS]
            if not self.operations or unknown:
                raise ValueError(
                    f"a data slot needs operations from {', '.join(DATA_OPERATIONS)}"
                    + (f", got {', '.join(unknown)}" if unknown else "")
                )
        elif self.kind in (SlotKind.MODEL, SlotKind.AGENT) and self.operations:
            raise ValueError(f"a {self.kind.value} slot has no operations")
        elif self.kind is SlotKind.CHANNEL and not self.operations:
            raise ValueError("a channel slot names the operations it needs of its Connection")
        return self

    @property
    def ceiling(self) -> DataClass:
        """The highest class the slot lets through; ``internal`` when the header names none."""
        return self.max_class or DataClass.INTERNAL


class AgentCard(BaseModel):
    """md agent header. Extra keys (A2A / MCP) are allowed and kept in front_matter; the needs of
    the agent are slots in ``requires`` (the A2A extension ``x-yorath-requires``)."""

    model_config = ConfigDict(extra="allow")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,98}$")
    description: str = ""
    runtime: Literal["native", "codex", "openclaw", "hermes", "dify", "external"] = "native"
    mode: AgentMode
    requires: dict[Annotated[str, StringConstraints(pattern=SLOT_NAME)], SlotSpec] = {}
    triggers: list[Literal["chat", "issue", "schedule", "api", "external"]] = ["chat"]
    hosting: Hosting = Hosting.MANAGED

    @model_validator(mode="before")
    @classmethod
    def _no_removed_fields(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for name in REMOVED_FIELDS:
                if name in data:
                    raise ValueError(
                        f"field {name!r} is removed: declare what the agent needs as slots in "
                        "requires, the Deployment binds them to resources"
                    )
        return data

    @model_validator(mode="after")
    def _one_model_slot(self) -> AgentCard:
        models = [n for n, s in self.requires.items() if s.kind is SlotKind.MODEL]
        if len(models) > 1:
            raise ValueError(f"one slot of kind model, got {', '.join(models)}")
        if self.runtime == "native" and not models:
            raise ValueError("a native agent needs one slot of kind model in requires")
        external = self.runtime in EXTERNAL_RUNTIMES
        if external and self.triggers != ["external"]:
            raise ValueError(
                f"an agent on runtime {self.runtime} is started by its workflow: "
                "triggers: [external]"
            )
        if not external and "external" in self.triggers:
            raise ValueError("trigger external is for runtime dify or external")
        return self

    @property
    def model_slot(self) -> str | None:
        return next((n for n, s in self.requires.items() if s.kind is SlotKind.MODEL), None)


class AgentFileError(ValueError):
    def __init__(self, path: Path, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path


@dataclass(frozen=True)
class ParsedAgent:
    card: AgentCard
    front_matter: dict[str, Any]
    body: str
    sha256: str


def parse_agent_file(path: Path) -> ParsedAgent:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n"):
        raise AgentFileError(path, "no YAML front matter at the start of the file")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise AgentFileError(path, "front matter is not closed with ---")
    try:
        front = yaml.safe_load(text[4:end]) or {}
    except yaml.YAMLError as exc:
        raise AgentFileError(path, f"YAML error: {exc}") from exc
    if not isinstance(front, dict):
        raise AgentFileError(path, "front matter must be a mapping")
    try:
        card = AgentCard.model_validate(front)
    except ValidationError as exc:
        missing = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" if e["loc"] else e["msg"]
            for e in exc.errors()
        )
        raise AgentFileError(path, missing) from exc
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return ParsedAgent(card=card, front_matter=front, body=text[end + 5 :], sha256=sha)


@dataclass(frozen=True)
class SyncResult:
    name: str
    revision_no: int
    created: bool


async def sync_agents_dir(session: AsyncSession, directory: Path) -> list[SyncResult]:
    """Creates an Agent by ``name`` and a new revision if the file sha256 changed, then the
    Deployments of the built-in agents in ``default`` from ``deployments.yaml``."""
    from yorath.control.deployments.builtin import apply_distribution

    results: list[SyncResult] = []
    paths = [*sorted(directory.glob("*.md")), *sorted((directory / CONNECTED_DIR).glob("*.md"))]
    for path in paths:
        parsed = parse_agent_file(path)
        results.append(await sync_one(session, path, parsed, directory))
    await session.commit()
    await apply_distribution(session, directory)
    return results


async def sync_custom_agents(
    session: AsyncSession, directory: Path
) -> tuple[list[SyncResult], list[str]]:
    """Custom agents from ``agents/custom``: people write these, errors do not block startup."""
    results: list[SyncResult] = []
    warnings: list[str] = []
    for path in sorted((directory / CUSTOM_DIR).glob("*.md")):
        try:
            parsed = parse_agent_file(path)
            taken = await _taken_by_other_file(session, parsed.card.name, path, directory)
            if taken:
                raise AgentFileError(path, f"name {parsed.card.name} is taken by file {taken}")
            results.append(await sync_one(session, path, parsed, directory))
        except AgentFileError as exc:
            warnings.append(str(exc))
    await session.commit()
    return results, warnings


async def _taken_by_other_file(
    session: AsyncSession, name: str, path: Path, base: Path
) -> str | None:
    latest = await session.scalar(
        select(AgentRevision)
        .join(Agent, Agent.id == AgentRevision.agent_id)
        .where(Agent.name == name)
        .order_by(AgentRevision.revision_no.desc())
        .limit(1)
    )
    if latest is None or latest.path == str(path.relative_to(base)):
        return None
    return latest.path


async def sync_one(
    session: AsyncSession, path: Path, parsed: ParsedAgent, base: Path, *, follow: bool = True
) -> SyncResult:
    """``follow``: Deployments with ``revision_policy: latest`` move to a new revision here; the
    panel form moves them itself after it has bound the new slots."""
    card = parsed.card
    runtime = await session.scalar(select(RuntimeType).where(RuntimeType.name == card.runtime))
    if runtime is None:
        raise AgentFileError(path, f"runtime {card.runtime!r} is not registered in runtime_types")
    agent = await session.scalar(select(Agent).where(Agent.name == card.name))
    if agent is None:
        agent = Agent(
            name=card.name,
            display_name=card.name,
            description=card.description or None,
            hosting=card.hosting,
            mode=card.mode,
            runtime_type_id=runtime.id,
            # a connected agent stays disabled until the owner connects it
            enabled=card.runtime not in CONNECTED_RUNTIMES,
        )
        session.add(agent)
        await session.flush()
    else:
        agent.description = card.description or None
        agent.hosting = card.hosting
        agent.mode = card.mode
        agent.runtime_type_id = runtime.id

    latest = await session.scalar(
        select(AgentRevision)
        .where(AgentRevision.agent_id == agent.id)
        .order_by(AgentRevision.revision_no.desc())
        .limit(1)
    )
    if latest is not None and latest.content_sha256 == parsed.sha256:
        return SyncResult(card.name, latest.revision_no, created=False)
    revision = AgentRevision(
        agent_id=agent.id,
        revision_no=(latest.revision_no + 1) if latest else 1,
        path=str(path.relative_to(base)),
        content_sha256=parsed.sha256,
        front_matter=parsed.front_matter,
    )
    session.add(revision)
    await session.flush()
    if follow:
        # Deployments with revision_policy latest follow the new revision and are checked again
        from yorath.control.deployments.service import follow_revision

        await follow_revision(session, revision)
    return SyncResult(card.name, revision.revision_no, created=True)
