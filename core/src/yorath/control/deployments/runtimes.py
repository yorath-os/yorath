"""``/runtime-types``: the runtimes an agent can declare, and the class ceiling of the external
ones (``dify``, ``external``) that only the ``owner`` sets (decision 50).

Lowering a ceiling rechecks every Deployment: one bound to a source or a Connection above the new
ceiling becomes ``degraded`` (``runtime_class_too_low``).
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from yorath.control.agents.loader import EXTERNAL_RUNTIMES
from yorath.control.deployments import external
from yorath.control.deployments.service import recheck
from yorath.control.identity.deps import CurrentUser, Db, Owner
from yorath.control.journal import AuditEventType, stage_audit
from yorath.control.model import DataClass, RuntimeType

router = APIRouter(prefix="/runtime-types", tags=["runtime-types"])


class RuntimeOut(BaseModel):
    name: str
    display_name: str
    external: bool
    max_data_class: str | None  # the ceiling in force for an external runtime


class CeilingIn(BaseModel):
    max_data_class: DataClass


async def _out(db: Db, row: RuntimeType) -> RuntimeOut:
    outside = row.name in EXTERNAL_RUNTIMES
    ceiling = (await external.runtime_type_ceiling(db, row.name)).value if outside else None
    return RuntimeOut(
        name=row.name, display_name=row.display_name, external=outside, max_data_class=ceiling
    )


@router.get("", response_model=list[RuntimeOut])
async def list_runtimes(_: CurrentUser, db: Db):
    rows = (await db.scalars(select(RuntimeType).order_by(RuntimeType.name))).all()
    return [await _out(db, r) for r in rows]


@router.put("/{name}", response_model=RuntimeOut)
async def set_ceiling(name: str, data: CeilingIn, owner: Owner, db: Db):
    row = await db.scalar(select(RuntimeType).where(RuntimeType.name == name))
    if row is None:
        raise HTTPException(404, detail="runtime_not_found")
    if name not in EXTERNAL_RUNTIMES:
        raise HTTPException(
            422,
            detail={"code": "not_an_external_runtime",
                    "message": f"Yorath runs {name} itself: it has no class ceiling"},
        )  # fmt: skip
    before = row.max_data_class
    row.max_data_class = data.max_data_class
    stage_audit(
        db, AuditEventType.RUNTIME_UPDATED, actor_principal_id=owner.id,
        details={"runtime": name, "before": before.value if before else None,
                 "after": data.max_data_class.value},
    )  # fmt: skip
    await db.commit()
    await recheck(db)
    return await _out(db, row)
