"""Policies as data: the ``policies`` table and the built-in default set (package files)."""

import hashlib
import uuid
from dataclasses import dataclass, field
from importlib import resources

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.model import Namespace, Policy
from yorath.db import utcnow

BUILTIN_PREFIX = "builtin:"


def builtin_policies() -> dict[str, str]:
    """{file name without extension: Cedar text} from ``yorath/enforcement/policies``."""
    folder = resources.files("yorath.enforcement") / "policies"
    return {
        p.name.removesuffix(".cedar"): p.read_text(encoding="utf-8")
        for p in sorted(folder.iterdir(), key=lambda p: p.name)
        if p.name.endswith(".cedar")
    }


def combine(parts: dict[str, str]) -> str:
    return "\n\n".join(
        f"// ===== {name} =====\n{text.strip()}" for name, text in sorted(parts.items())
    )


def _sha(text: str) -> str:
    return hashlib.sha256(text.strip().encode()).hexdigest()


async def load_policy_text(session: AsyncSession, namespace_id: uuid.UUID) -> str | None:
    """Combined text of the Namespace's enabled policies, which apply only to its runs; None when
    the Namespace has no rows yet (the core uses the built-in set)."""
    rows = (
        await session.scalars(
            select(Policy).where(Policy.namespace_id == namespace_id).order_by(Policy.name)
        )
    ).all()
    if not rows:
        return None
    return combine({r.name: r.cedar for r in rows if r.enabled})


async def load_all_policies(session: AsyncSession) -> dict[uuid.UUID, str | None]:
    """{Namespace id: its policy text} for every Namespace, to load the PDP at start."""
    ids = (await session.scalars(select(Namespace.id))).all()
    return {ns: await load_policy_text(session, ns) for ns in ids}


@dataclass
class SyncReport:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


async def sync_default_policies(session: AsyncSession, namespace_id: uuid.UUID) -> SyncReport:
    """Creates the Namespace's rows of the built-in set; updates only those nobody has edited."""
    report = SyncReport()
    existing = {
        p.name: p
        for p in (
            await session.scalars(select(Policy).where(Policy.namespace_id == namespace_id))
        ).all()
    }
    for name, text in builtin_policies().items():
        marker = BUILTIN_PREFIX + _sha(text)
        row = existing.get(name)
        if row is None:
            session.add(
                Policy(namespace_id=namespace_id, name=name, cedar=text, description=marker)
            )
            report.created.append(name)
            continue
        if row.description == marker:
            continue
        builtin_hash_unchanged = (row.description or "").startswith(BUILTIN_PREFIX) and _sha(
            row.cedar
        ) == (row.description or "")[len(BUILTIN_PREFIX) :]
        if builtin_hash_unchanged:
            row.cedar, row.description, row.updated_at = text, marker, utcnow()
            report.updated.append(name)
        else:
            report.warnings.append(
                f"{name}: text edited by the owner, built-in version not applied"
            )
    await session.commit()
    return report
