"""Deployment keys and idempotency records of the operations API (decision 50).

A Deployment key is how a workflow outside Yorath (Dify, a Python script) calls the operations of
one Deployment: the key names the Deployment, and through it the Namespace, the bindings and the
service account. The database keeps its sha256 and a visible prefix only; the value is shown once.

An idempotency record remembers the outcome of a ``write`` or ``send`` call by the key the caller
sent (``Idempotency-Key``), so a repeated event does not write twice.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from yorath.db import Base, CreatedAt, UUIDPk, enum_column


class DeploymentKey(UUIDPk, CreatedAt, Base):
    __tablename__ = "deployment_keys"
    __table_args__ = (Index("ix_deployment_keys_deployment", "deployment_id"),)

    deployment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("deployments.id", ondelete="CASCADE")
    )
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    prefix: Mapped[str] = mapped_column(String(32))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_from: Mapped[str | None] = mapped_column(String(64))


class IdempotencyState(StrEnum):
    IN_PROGRESS = "in_progress"
    DONE = "done"
    UNKNOWN = "unknown"  # the server did not answer in time: the write may or may not be done


class IdempotencyRecord(UUIDPk, CreatedAt, Base):
    __tablename__ = "idempotency_records"
    __table_args__ = (UniqueConstraint("deployment_id", "operation_id", "key"),)

    deployment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("deployments.id", ondelete="CASCADE")
    )
    operation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("operations.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(255))
    request_hash: Mapped[str] = mapped_column(String(64))
    state: Mapped[IdempotencyState] = mapped_column(
        enum_column(IdempotencyState, "idempotency_state")
    )
    # the answer the first call got: status and body, returned again to a repeat
    status_code: Mapped[int | None]
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    execution_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("executions.id"))
