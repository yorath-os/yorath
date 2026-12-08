"""Update step for custom agents (decision 48): a file of ``agents/custom`` with the removed header
fields (``tools``, ``data``, ``model``, ``models``, ``max_data_class``) is rewritten with slots in
``requires``, and its Deployment in ``default`` binds them to the same sources and models.

The previous file is kept next to it as ``<name>.md.bak-<version>``; ``agent.migrated`` goes to
the audit. Old revisions stay in the database for the history of their Executions, but no
Deployment points at them.
"""

from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import (
    CUSTOM_DIR,
    REMOVED_FIELDS,
    AgentFileError,
    parse_agent_file,
    sync_one,
)
from yorath.control.deployments import service as deployments
from yorath.control.journal import AuditEventType, stage_audit
from yorath.control.model import (
    DEFAULT_NAMESPACE_ID,
    Agent,
    AssetKind,
    DataAsset,
    DeploymentStatus,
    Namespace,
)

DATA_TOOLS = {"search_docs": ("docs", "search"), "read_doc": ("docs", "read"),
              "query_records": ("records", "query")}  # fmt: skip
OTHER_TOOLS = {"web_search": "web", "github": "github"}


def _split(text: str) -> tuple[dict[str, Any], str] | None:
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end < 0:
        return None
    head = yaml.safe_load(text[4:end]) or {}
    return (head, text[end + 5 :]) if isinstance(head, dict) else None


async def _asset(session: AsyncSession, ref: str) -> DataAsset | None:
    """A name of ``default``, or ``<namespace>/<source>`` of a granted source."""
    space, sep, name = ref.partition("/")
    if not sep:
        return await session.scalar(
            select(DataAsset).where(
                DataAsset.namespace_id == DEFAULT_NAMESPACE_ID, DataAsset.name == ref
            )
        )
    return await session.scalar(
        select(DataAsset)
        .join(Namespace, Namespace.id == DataAsset.namespace_id)
        .where(Namespace.name == space, DataAsset.name == name)
    )


async def convert(
    session: AsyncSession, head: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """The new header and the bindings that give the agent what its old header named."""
    tools: list[str] = []
    agents: list[str] = []
    for item in head.get("tools") or []:
        if isinstance(item, str):
            tools.append(item)
        elif isinstance(item, dict):
            for name, targets in item.items():
                tools.append(str(name))
                if name == "ask_agent":
                    agents.extend(str(t) for t in targets or [])
    ceiling = str(head.get("max_data_class") or "internal")
    model = str(head.get("model") or "local/default")
    models = [model, *[str(m) for m in head.get("models") or [] if m != model]]
    requires: dict[str, Any] = {}
    bindings: dict[str, list[str]] = {}
    for tool in tools:
        if tool in DATA_TOOLS:
            slot, op = DATA_TOOLS[tool]
            spec = requires.setdefault(
                slot, {"kind": "data", "operations": [], "max_class": ceiling}
            )
            spec["operations"].append(op)
        elif tool in OTHER_TOOLS:
            requires[OTHER_TOOLS[tool]] = {"kind": "tool", "operations": [tool]}
            bindings[OTHER_TOOLS[tool]] = [f"yorath.{tool}"]  # the catalog operation
    if agents:
        requires["agents"] = {"kind": "agent"}
        bindings["agents"] = agents
    requires["model"] = {"kind": "model", "max_class": ceiling}
    bindings["model"] = models
    for ref in head.get("data") or []:
        asset = await _asset(session, str(ref))
        if asset is None:
            continue
        slot = "records" if asset.kind is AssetKind.RECORDS else "docs"
        if slot in requires:
            own = asset.namespace_id == DEFAULT_NAMESPACE_ID
            bindings.setdefault(slot, []).append(asset.name if own else str(asset.id))
    out = {k: v for k, v in head.items() if k not in REMOVED_FIELDS}
    out["requires"] = requires
    return out, bindings


async def migrate_custom_agents(session: AsyncSession, directory: Path, version: str) -> list[str]:
    """Rewrites the custom files of the removed format; returns one line per file for the log."""
    lines: list[str] = []
    for path in sorted((directory / CUSTOM_DIR).glob("*.md")):
        text = path.read_text(encoding="utf-8")
        try:
            split = _split(text)
        except yaml.YAMLError:
            continue  # the sync reports it with the file name
        if split is None or not any(f in split[0] for f in REMOVED_FIELDS):
            continue
        head, body = split
        front, bindings = await convert(session, head)
        backup = path.with_name(f"{path.name}.bak-{version}")
        backup.write_text(text, encoding="utf-8")
        new = f"---\n{yaml.safe_dump(front, allow_unicode=True, sort_keys=False)}---\n{body}"
        path.write_text(new, encoding="utf-8")
        try:
            result = await sync_one(session, path, parse_agent_file(path), directory)
        except AgentFileError as exc:
            path.write_text(text, encoding="utf-8")  # the old file stays; the sync warns
            lines.append(f"warning: {path.name}: not migrated: {exc}")
            await session.rollback()
            continue
        agent = await session.scalar(select(Agent).where(Agent.name == front["name"]))
        assert agent is not None
        deployment = await deployments.deployment_of(session, agent.id, DEFAULT_NAMESPACE_ID)
        try:
            if deployment is None:
                deployment = await deployments.create(
                    session, DEFAULT_NAMESPACE_ID, None, agent.name, bindings
                )
            else:
                await deployments.set_bindings(session, deployment, None, bindings)
            if deployment.status is DeploymentStatus.DRAFT:
                await deployments.activate(session, deployment, None)
        except deployments.DeploymentError as exc:
            lines.append(f"warning: {agent.name}: Deployment in default needs attention: {exc}")
        stage_audit(
            session, AuditEventType.AGENT_MIGRATED,
            namespace_id=DEFAULT_NAMESPACE_ID, agent_id=agent.id,
            details={"agent": agent.name, "path": str(path.relative_to(directory)),
                     "backup": backup.name, "revision": result.revision_no,
                     "bindings": bindings},
        )  # fmt: skip
        await session.commit()
        lines.append(f"{agent.name}: migrated to slots, previous file kept as {backup.name}")
    return lines
