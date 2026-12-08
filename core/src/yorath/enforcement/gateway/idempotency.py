"""Idempotency of ``write`` and ``send`` calls by an external workflow (decision 50).

The caller sends ``Idempotency-Key`` (IETF draft-ietf-httpapi-idempotency-key-header). The first
call with a key records ``in_progress`` before it reaches the server; its outcome becomes ``done``
with the answer, or ``unknown`` when the server did not answer in time. A repeat with the same key
and body gets the first answer marked ``replayed``; with another body it is refused; while the
first is in progress, or when its outcome is unknown, it is refused too and nothing is written a
second time. Reconciling an unknown outcome with the provider is Later. A record lives 7 days.
"""

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.model import IdempotencyRecord, IdempotencyState
from yorath.db import utcnow

HEADER = "Idempotency-Key"
MAX_KEY = 255
RETENTION = timedelta(days=7)


def request_hash(slot: str, operation: str, arguments: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"slot": slot, "operation": operation, "arguments": arguments},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )  # fmt: skip
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class Claim:
    record: IdempotencyRecord
    fresh: bool  # this call made the record and goes to the server


async def claim(
    session: AsyncSession,
    *,
    deployment_id: uuid.UUID,
    operation_id: uuid.UUID,
    key: str,
    digest: str,
    execution_id: uuid.UUID,
) -> Claim:
    """The record of the key: a new ``in_progress`` one for this call, or the one already there."""
    await session.execute(
        delete(IdempotencyRecord).where(
            IdempotencyRecord.deployment_id == deployment_id,
            IdempotencyRecord.created_at < utcnow() - RETENTION,
        )
    )
    made = await session.scalar(
        insert(IdempotencyRecord)
        .values(
            id=uuid.uuid7(),
            deployment_id=deployment_id,
            operation_id=operation_id,
            key=key,
            request_hash=digest,
            state=IdempotencyState.IN_PROGRESS.value,
            execution_id=execution_id,
            created_at=utcnow(),
        )  # fmt: skip
        .on_conflict_do_nothing(index_elements=["deployment_id", "operation_id", "key"])
        .returning(IdempotencyRecord.id)
    )
    await session.commit()
    record = await session.scalar(
        select(IdempotencyRecord)
        .where(
            IdempotencyRecord.deployment_id == deployment_id,
            IdempotencyRecord.operation_id == operation_id,
            IdempotencyRecord.key == key,
        )
        .execution_options(populate_existing=True)
    )
    assert record is not None
    return Claim(record, fresh=made is not None)


async def settle(
    session: AsyncSession,
    record: IdempotencyRecord,
    state: IdempotencyState | None,
    status_code: int,
    body: dict[str, Any],
) -> None:
    """The outcome of the call that made the record; ``None`` forgets the record: the call never
    reached the server (refused before it, or the connection failed), a repeat may try again."""
    if state is None:
        await session.execute(delete(IdempotencyRecord).where(IdempotencyRecord.id == record.id))
    else:
        await session.execute(
            update(IdempotencyRecord)
            .where(IdempotencyRecord.id == record.id)
            .values(state=state, status_code=status_code, result=body)
        )
    await session.commit()
