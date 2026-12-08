"""Connections: a mailbox, queue or account of a provider in one Namespace (decision 49).

The ``admin`` of the Namespace creates, changes and disables them. The settings (``config``) are
not secret and are checked against the provider's schema; the secret goes to the secret store under
``connection/<id>`` and is never returned: a view says only whether one is set. An empty list of
allowed operations allows none. A change that narrows what a Connection allows, and disabling it,
recheck the Deployments of its Namespace only.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import jsonschema
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.deployments.service import recheck
from yorath.control.journal import AuditEventType, stage_audit
from yorath.control.model import (
    Connection,
    DataClass,
    Namespace,
    Operation,
    OperationState,
    ToolProvider,
)
from yorath.control.model.tools import CONNECTION_NAME
from yorath.db import utcnow
from yorath.enforcement.secrets import DbSecretStore, SecretStoreUnavailable

SECRET_PREFIX = "connection/"


class ConnectionSetupError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def secret_name(connection_id: uuid.UUID) -> str:
    return f"{SECRET_PREFIX}{connection_id}"


async def _provider(session: AsyncSession, name: str) -> ToolProvider:
    provider = await session.scalar(select(ToolProvider).where(ToolProvider.name == name))
    if provider is None:
        raise ConnectionSetupError(404, "provider_not_found", f"no provider {name} in the catalog")
    return provider


async def _check_operations(
    session: AsyncSession, provider: ToolProvider, names: list[str]
) -> list[str]:
    have = set(
        (
            await session.scalars(
                select(Operation.name).where(
                    Operation.provider_id == provider.id,
                    Operation.state != OperationState.REMOVED,
                )
            )
        ).all()
    )
    unknown = sorted(set(names) - have)
    if unknown:
        raise ConnectionSetupError(
            422, "operation_not_supported",
            f"provider {provider.name} has no operation {', '.join(unknown)}",
        )  # fmt: skip
    return sorted(set(names))


def _check_config(provider: ToolProvider, config: dict[str, Any]) -> None:
    if provider.config_schema is None:
        return
    try:
        jsonschema.validate(config, provider.config_schema)
    except jsonschema.ValidationError as exc:
        raise ConnectionSetupError(
            422, "config_invalid", f"config does not fit provider {provider.name}: {exc.message}"
        ) from exc


async def _put_secret(
    session: AsyncSession, secrets: DbSecretStore, connection: Connection, secret: str
) -> None:
    try:
        await secrets.stage_put(session, secret_name(connection.id), secret)
    except SecretStoreUnavailable as exc:
        raise ConnectionSetupError(503, "secret_store_unavailable", str(exc)) from exc
    connection.secret_ref = secret_name(connection.id)


def _details(connection: Connection, provider: ToolProvider, **extra: Any) -> dict[str, Any]:
    """What the audit keeps of a Connection: never the secret, never the settings' values."""
    return {
        "connection": connection.name, "connection_id": str(connection.id),
        "provider": provider.name, "operations": list(connection.allowed_operations),
        "config_keys": sorted(connection.config), "secret_set": connection.secret_ref is not None,
        "data_class": connection.data_class.value, **extra,
    }  # fmt: skip


async def create(
    session: AsyncSession,
    secrets: DbSecretStore,
    namespace_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    *,
    name: str,
    provider: str,
    config: dict[str, Any],
    secret: str | None,
    allowed_operations: list[str],
    data_class: DataClass,
) -> Connection:
    if not re.match(CONNECTION_NAME, name):
        raise ConnectionSetupError(422, "bad_name", "a connection name is a DNS label: a-z, 0-9, -")
    found = await session.scalar(
        select(Connection.id).where(
            Connection.namespace_id == namespace_id, Connection.name == name
        )
    )
    if found:
        raise ConnectionSetupError(
            409, "connection_exists", f"connection {name} already exists here"
        )
    row = await _provider(session, provider)
    _check_config(row, config)
    connection = Connection(
        namespace_id=namespace_id, provider_id=row.id, name=name, config=config,
        allowed_operations=await _check_operations(session, row, allowed_operations),
        data_class=data_class, created_by=actor_id,
    )  # fmt: skip
    session.add(connection)
    await session.flush()
    if secret:
        await _put_secret(session, secrets, connection, secret)
    stage_audit(
        session, AuditEventType.CONNECTION_CREATED, namespace_id=namespace_id,
        actor_principal_id=actor_id, details=_details(connection, row),
    )  # fmt: skip
    await session.flush()
    return connection


async def update(
    session: AsyncSession,
    secrets: DbSecretStore,
    connection: Connection,
    actor_id: uuid.UUID | None,
    *,
    config: dict[str, Any] | None = None,
    secret: str | None = None,
    allowed_operations: list[str] | None = None,
    data_class: DataClass | None = None,
) -> Connection:
    """Changes what is given; checks everything before anything is changed. Commits, rechecks the
    Namespace."""
    provider = await session.get(ToolProvider, connection.provider_id)
    assert provider is not None
    if config is not None:
        _check_config(provider, config)
    allowed = (
        await _check_operations(session, provider, allowed_operations)
        if allowed_operations is not None
        else None
    )
    changed = []
    if config is not None:
        connection.config = config
        changed.append("config")
    if allowed is not None:
        connection.allowed_operations = allowed
        changed.append("operations")
    if secret:
        await _put_secret(session, secrets, connection, secret)
        changed.append("secret")
    if data_class is not None and data_class is not connection.data_class:
        connection.data_class = data_class
        changed.append("data_class")
    connection.updated_at = utcnow()
    stage_audit(
        session, AuditEventType.CONNECTION_UPDATED, namespace_id=connection.namespace_id,
        actor_principal_id=actor_id, details=_details(connection, provider, changed=changed),
    )  # fmt: skip
    await session.commit()
    await recheck(session, connection.namespace_id)
    return connection


async def set_enabled(
    session: AsyncSession, connection: Connection, actor_id: uuid.UUID | None, enabled: bool
) -> Connection:
    """Takes effect on the next call, in this Namespace only."""
    provider = await session.get(ToolProvider, connection.provider_id)
    assert provider is not None
    connection.enabled = enabled
    connection.updated_at = utcnow()
    stage_audit(
        session,
        AuditEventType.CONNECTION_ENABLED if enabled else AuditEventType.CONNECTION_DISABLED,
        namespace_id=connection.namespace_id, actor_principal_id=actor_id,
        details=_details(connection, provider),
    )  # fmt: skip
    await session.commit()
    await recheck(session, connection.namespace_id)
    return connection


@dataclass
class ConnectionView:
    id: uuid.UUID
    name: str
    namespace: str
    provider: str
    config: dict[str, Any]
    secret_set: bool
    allowed_operations: list[str]
    enabled: bool
    data_class: str
    created_at: datetime


async def view(session: AsyncSession, connection: Connection) -> ConnectionView:
    provider = await session.get(ToolProvider, connection.provider_id)
    namespace = await session.get(Namespace, connection.namespace_id)
    assert provider is not None and namespace is not None
    return ConnectionView(
        id=connection.id, name=connection.name, namespace=namespace.name, provider=provider.name,
        config=dict(connection.config), secret_set=connection.secret_ref is not None,
        allowed_operations=list(connection.allowed_operations), enabled=connection.enabled,
        data_class=connection.data_class.value, created_at=connection.created_at,
    )  # fmt: skip


async def in_namespace(session: AsyncSession, namespace_id: uuid.UUID) -> list[Connection]:
    return list(
        (
            await session.scalars(
                select(Connection)
                .where(Connection.namespace_id == namespace_id)
                .order_by(Connection.name)
            )
        ).all()
    )
