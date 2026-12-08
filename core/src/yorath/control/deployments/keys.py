"""Deployment keys (decision 50): how a workflow outside Yorath calls the operations of one
Deployment.

The ``admin`` of the Namespace issues a key for a Deployment of an agent on an external runtime
(``dify``, ``external``). The value is shown once and stored as sha256 with a visible prefix. A
Deployment has at most two live keys: enough to move a workflow to a new key and revoke the old one
without a pause. A key may expire; revoking and expiry act on the next call. A key works only while
its Deployment is ``active``. Each call records its source address.

The key names the Deployment and nothing else: its Namespace, bindings and service account follow
from it. Accepted risk (decision 50): a stolen key reads what the slots of its Deployment are bound
to until it is revoked; it never crosses into another Namespace.
"""

import hashlib
import secrets
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import EXTERNAL_RUNTIMES
from yorath.control.deployments.service import DeploymentError, card_of
from yorath.control.journal import AuditEventType, stage_audit
from yorath.control.model import (
    Agent,
    AgentRevision,
    Deployment,
    DeploymentKey,
    Namespace,
    ServiceAccount,
    User,
)
from yorath.db import utcnow

KEY_PREFIX = "yrd_"
SHOWN_CHARS = len(KEY_PREFIX) + 8
MAX_LIVE = 2
_BASE62 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def _base62(raw: bytes) -> str:
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 62)
        out = _BASE62[r] + out
    return out.rjust(43, "0")  # 32 bytes are at most 43 base62 digits


def new_token() -> str:
    return KEY_PREFIX + _base62(secrets.token_bytes(32))


def key_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_live(key: DeploymentKey, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return key.revoked_at is None and (key.expires_at is None or key.expires_at > now)


async def keys_of(session: AsyncSession, deployment: Deployment) -> list[DeploymentKey]:
    return list(
        (
            await session.scalars(
                select(DeploymentKey)
                .where(DeploymentKey.deployment_id == deployment.id)
                .order_by(DeploymentKey.created_at)
            )
        ).all()
    )


async def runtime_of(session: AsyncSession, deployment: Deployment) -> str:
    revision = await session.get(AgentRevision, deployment.agent_revision_id)
    assert revision is not None  # a foreign key
    try:
        return card_of(revision).runtime
    except ValueError:
        return "native"


def _details(deployment: Deployment, key: DeploymentKey, **extra: object) -> dict:
    """What the audit keeps of a key: its id and prefix, never the value."""
    return {
        "deployment_id": str(deployment.id), "key_id": str(key.id), "prefix": key.prefix,
        "expires_at": key.expires_at.isoformat() if key.expires_at else None, **extra,
    }  # fmt: skip


async def issue(
    session: AsyncSession,
    deployment: Deployment,
    actor_id: uuid.UUID | None,
    *,
    expires_at: datetime | None = None,
) -> tuple[DeploymentKey, str]:
    """A new key; 409 at two live keys, 422 for an agent that Yorath runs itself or a past
    expiry. Staged with its audit event: the caller commits."""
    runtime = await runtime_of(session, deployment)
    if runtime not in EXTERNAL_RUNTIMES:
        raise DeploymentError(
            422, "not_an_external_runtime",
            f"a Deployment key is for an agent on runtime dify or external, not {runtime}",
        )  # fmt: skip
    now = utcnow()
    if expires_at is not None and expires_at <= now:
        raise DeploymentError(422, "expiry_in_the_past", "the key would expire before it is used")
    live = [k for k in await keys_of(session, deployment) if is_live(k, now)]
    if len(live) >= MAX_LIVE:
        raise DeploymentError(
            409, "too_many_keys",
            f"the Deployment has {MAX_LIVE} live keys: revoke one before issuing another",
        )  # fmt: skip
    token = new_token()
    key = DeploymentKey(
        deployment_id=deployment.id, key_hash=key_hash(token), prefix=token[:SHOWN_CHARS],
        created_by=actor_id, expires_at=expires_at,
    )  # fmt: skip
    session.add(key)
    await session.flush()
    stage_audit(
        session, AuditEventType.DEPLOYMENT_KEY_CREATED,
        namespace_id=deployment.namespace_id, actor_principal_id=actor_id,
        agent_id=deployment.agent_id, details=_details(deployment, key),
    )  # fmt: skip
    return key, token


async def revoke(
    session: AsyncSession, deployment: Deployment, key: DeploymentKey, actor_id: uuid.UUID | None
) -> None:
    if key.revoked_at is not None:
        return
    key.revoked_at = utcnow()
    stage_audit(
        session, AuditEventType.DEPLOYMENT_KEY_REVOKED,
        namespace_id=deployment.namespace_id, actor_principal_id=actor_id,
        agent_id=deployment.agent_id, details=_details(deployment, key),
    )  # fmt: skip
    await session.flush()


async def resolve_key(
    session: AsyncSession, token: str, source: str | None
) -> tuple[DeploymentKey, Deployment] | None:
    """The key and its Deployment; ``None`` for anything that is not a live key. The caller checks
    that the Deployment is active. Records the time and address of the call."""
    if not token.startswith(KEY_PREFIX):
        return None
    key = await session.scalar(
        select(DeploymentKey)
        .where(DeploymentKey.key_hash == key_hash(token))
        .execution_options(populate_existing=True)
    )
    if key is None or not is_live(key):
        return None
    deployment = await session.get(Deployment, key.deployment_id, populate_existing=True)
    if deployment is None:
        return None
    key.last_used_at = utcnow()
    key.last_used_from = (source or "")[:64] or None
    await session.commit()
    return key, deployment


async def service_account(session: AsyncSession, deployment: Deployment) -> ServiceAccount:
    """The account the calls of a Deployment key run as (mode ``autonomous``): one per
    Deployment, so the journal of each Namespace names its own principal."""
    found = await session.scalar(
        select(ServiceAccount).where(ServiceAccount.deployment_id == deployment.id)
    )
    if found is not None:
        return found
    agent = await session.get(Agent, deployment.agent_id)
    namespace = await session.get(Namespace, deployment.namespace_id)
    assert agent is not None and namespace is not None
    owner_id = agent.owner_id or await session.scalar(
        select(User.id).where(User.role == "owner").order_by(User.created_at).limit(1)
    )
    if owner_id is None:
        raise DeploymentError(503, "no_owner", "the installation has no owner yet")
    account = ServiceAccount(
        display_name=f"{agent.name}@{namespace.name}-svc", owner_user_id=owner_id,
        agent_id=agent.id, deployment_id=deployment.id,
    )  # fmt: skip
    session.add(account)
    await session.commit()
    return account
