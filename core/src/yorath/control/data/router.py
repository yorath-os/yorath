"""``/data/*``: sources and documents of the request Namespace.

Sources are managed by its ``admin``, documents by its ``editor`` (and ``admin``). A source or a
document of another Namespace is answered like a missing one (``resolve``)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from sqlalchemy import select

from yorath.control import demo
from yorath.control.agents.loader import SlotKind, SlotSpec
from yorath.control.data import service
from yorath.control.data.schemas import (
    AssetCreate,
    AssetOut,
    AssetUpdate,
    DocumentDetail,
    DocumentOut,
)
from yorath.control.data.service import DataError
from yorath.control.demo import DemoResult
from yorath.control.deployments.bindings import Bindings, BoundSlot
from yorath.control.deployments.service import bindings_of, card_of
from yorath.control.identity.deps import Db, JournalDep
from yorath.control.model import (
    DEFAULT_NAMESPACE_ID,
    Agent,
    AgentMode,
    AgentRevision,
    DataAsset,
    DataClass,
    Document,
    DocumentStatus,
    Hosting,
    User,
)
from yorath.control.namespaces.scope import NsAdmin, NsEditor, RequestScope
from yorath.enforcement.gateway.context import agent_deployment
from yorath.enforcement.namespaces import MANAGE, NotFound, ResourceKind, resolve
from yorath.runtime.rag.indexer import IndexError_
from yorath.runtime.rag.search import search

router = APIRouter(prefix="/data", tags=["data"])

ERROR_STATUS = {
    "name_taken": 409,
    "already_enabled": 409,
    "duplicate": 409,
    "too_large": 413,
    "empty": 422,
    "unsupported": 415,
    "class_below_asset": 422,
}


def _raise(exc: DataError) -> None:
    raise HTTPException(
        ERROR_STATUS.get(exc.code, 422), detail={"code": exc.code, "message": str(exc), **exc.extra}
    ) from exc


async def _asset(
    db: Db, journal: JournalDep, scope: RequestScope, asset_id: uuid.UUID
) -> DataAsset:
    try:
        asset: DataAsset = await resolve(
            db, journal, scope, ResourceKind.DATA_ASSET, asset_id, MANAGE
        )
    except NotFound:
        raise HTTPException(404, detail="asset_not_found") from None
    return asset


async def _document(
    db: Db, journal: JournalDep, scope: RequestScope, document_id: uuid.UUID
) -> Document:
    try:
        doc: Document = await resolve(
            db, journal, scope, ResourceKind.DOCUMENT, document_id, MANAGE
        )
    except NotFound:
        raise HTTPException(404, detail="document_not_found") from None
    return doc


async def _asset_out(db: Db, assets: list[DataAsset], namespace_id: uuid.UUID) -> list[AssetOut]:
    counts = await service.document_counts(db, namespace_id)
    rows = await service.record_counts(db, namespace_id)
    return [
        AssetOut.model_validate(a).model_copy(
            update={"documents": counts.get(a.id, 0), "records": rows.get(a.id, 0)}
        )
        for a in assets
    ]


@router.get("/assets", response_model=list[AssetOut])
async def list_assets(scope: NsEditor, db: Db):
    if scope.namespace_id == DEFAULT_NAMESPACE_ID and scope.is_owner:
        await service.ensure_default_asset(db, scope.user)
    assets = await db.scalars(
        select(DataAsset)
        .where(DataAsset.namespace_id == scope.namespace_id)
        .order_by(DataAsset.name)
    )
    return await _asset_out(db, list(assets.all()), scope.namespace_id)


@router.post("/assets", response_model=AssetOut, status_code=201)
async def create_asset(data: AssetCreate, scope: NsAdmin, db: Db):
    try:
        asset = await service.create_asset(db, data, scope.user, scope.namespace_id)
    except DataError as exc:
        _raise(exc)
    return (await _asset_out(db, [asset], scope.namespace_id))[0]


@router.patch("/assets/{asset_id}", response_model=AssetOut)
async def update_asset(
    asset_id: uuid.UUID, data: AssetUpdate, scope: NsAdmin, db: Db, journal: JournalDep
):
    asset = await _asset(db, journal, scope, asset_id)
    updated = await service.update_asset(db, asset, data)
    return (await _asset_out(db, [updated], scope.namespace_id))[0]


@router.post("/assets/{asset_id}/documents", response_model=DocumentOut, status_code=201)
async def upload_document(
    asset_id: uuid.UUID,
    scope: NsEditor,
    db: Db,
    journal: JournalDep,
    request: Request,
    file: Annotated[UploadFile, File()],
    data_class: Annotated[DataClass | None, Form()] = None,
):
    asset = await _asset(db, journal, scope, asset_id)
    settings = request.app.state.settings
    try:
        doc = await service.upload_document(
            db,
            journal,
            asset,
            filename=file.filename or "upload",
            data=await file.read(),
            data_class=data_class,
            actor=scope.user,
            documents_dir=settings.documents_dir,
            max_bytes=settings.max_upload_mb * 1024 * 1024,
        )
    except DataError as exc:
        _raise(exc)
    if doc.status is DocumentStatus.PARSED and getattr(request.app.state, "indexer", None):
        request.app.state.indexer.schedule(doc.id)
    return doc


@router.post("/assets/{asset_id}/records", status_code=201)
async def upload_records(
    asset_id: uuid.UUID,
    scope: NsEditor,
    db: Db,
    journal: JournalDep,
    request: Request,
    file: Annotated[UploadFile, File()],
) -> dict[str, int]:
    asset = await _asset(db, journal, scope, asset_id)
    limit = request.app.state.settings.max_upload_mb * 1024 * 1024
    data = await file.read()
    if len(data) > limit:
        raise HTTPException(413, detail={"code": "too_large", "message": "the file is too large"})
    try:
        rows = await service.upload_records(
            db,
            journal,
            asset,
            filename=file.filename or "upload.csv",
            data=data,
            actor=scope.user,
        )
    except DataError as exc:
        _raise(exc)
    return {"rows": rows}


@router.post("/demo-hr", status_code=201)
async def enable_demo_hr(
    scope: NsAdmin, db: Db, journal: JournalDep, request: Request
) -> DemoResult:
    """Passwords are shown here once: a repeated call is rejected. The demo set and its users go
    to ``default``, where the built-in agents run; the owner enables it."""
    if not scope.is_owner:
        raise HTTPException(403, detail="forbidden")
    owner = scope.user
    settings = request.app.state.settings
    try:
        result, doc = await demo.enable(
            db, journal, owner=owner, documents_dir=settings.documents_dir,
            max_bytes=settings.max_upload_mb * 1024 * 1024,
        )  # fmt: skip
    except DataError as exc:
        _raise(exc)
    if doc and doc.status is DocumentStatus.PARSED and getattr(request.app.state, "indexer", None):
        request.app.state.indexer.schedule(doc.id)
    return result


@router.post("/documents/{document_id}/index")
async def reindex_document(
    document_id: uuid.UUID, scope: NsEditor, db: Db, journal: JournalDep, request: Request
) -> dict:
    await _document(db, journal, scope, document_id)
    try:
        chunks = await request.app.state.indexer.run(document_id)
    except IndexError_ as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — the cause is already in the document status
        raise HTTPException(502, detail=f"indexing_failed: {exc}") from exc
    return {"document_id": str(document_id), "chunks": chunks}


class _DebugSearch:
    """The admin's debug search as a search scope: the admin is the principal."""

    def __init__(self, scope: RequestScope, agent: Agent, bindings: Bindings) -> None:
        self._scope, self.agent, self.bindings = scope, agent, bindings

    @property
    def namespace_id(self) -> uuid.UUID:
        return self._scope.namespace_id

    @property
    def effective_principal(self) -> User:
        return self._scope.user

    @property
    def principal_roles(self) -> frozenset[str]:
        return self._scope.roles

    def audit_fields(self) -> dict:
        return self._scope.audit_fields()


def _search_slot(asset_ids: list[uuid.UUID]) -> BoundSlot:
    """Synthetic slot of the admin's debug search: every source of the Namespace, no ceiling."""
    spec = SlotSpec(kind=SlotKind.DATA, operations=["search"], max_class=DataClass.RESTRICTED)
    return BoundSlot("search", spec, assets=tuple(asset_ids))


@router.get("/search")
async def search_documents(
    q: str, scope: NsAdmin, db: Db, journal: JournalDep, request: Request, agent: str | None = None
) -> dict:
    """Debug search in the request Namespace: as the admin sees it, through an agent of the
    Namespace or unrestricted."""
    if agent:
        row = await db.scalar(select(Agent).where(Agent.name == agent))
        deployment = await agent_deployment(db, row, scope.namespace_id) if row else None
        if row is None or deployment is None:
            raise HTTPException(404, detail="agent_not_found")
        rev = await db.get(AgentRevision, deployment.agent_revision_id)
        assert rev is not None
        bindings = await bindings_of(db, deployment, card_of(rev))
        # the agent's first slot that searches documents, as its run would use it
        slot = next(
            (bindings.slots[n] for n in bindings.slots_for("search_docs")),
            _search_slot([]),
        )
    else:
        row = Agent(name="owner-search", display_name="owner-search", hosting=Hosting.MANAGED,
                    mode=AgentMode.DELEGATED, runtime_type_id=uuid.uuid7())  # fmt: skip
        assets = await db.scalars(
            select(DataAsset.id).where(
                DataAsset.namespace_id == scope.namespace_id, DataAsset.enabled.is_(True)
            )
        )
        slot = _search_slot(list(assets.all()))
        bindings = Bindings({slot.name: slot})
    state = request.app.state
    model = await _embeddings_model(db)
    embed = state.indexer._embed_factory(model)  # noqa: SLF001
    result = await search(
        db, state.pdp, embed, q, scope=_DebugSearch(scope, row, bindings), slot=slot,
        journal=journal, params=state.manifest.rag,
    )  # fmt: skip
    return {
        "hits": [
            {
                "document_id": str(h.document_id),
                "asset": h.asset_name,
                "filename": h.filename,
                "heading_path": h.heading_path,
                "data_class": h.data_class.value,
                "score": round(h.score, 5),
                "text": h.text,
            }
            for h in result.hits
        ],
        "max_data_class": result.max_data_class.value if result.max_data_class else None,
        "assets": [
            {
                "name": d.name,
                "data_class": d.data_class.value,
                "allowed": d.allowed,
                "reason": d.reason_text,
            }
            for d in result.decisions
        ],
    }


async def _embeddings_model(db: Db) -> str:
    from yorath.runtime.rag.indexer import embeddings_model

    try:
        return await embeddings_model(db)
    except IndexError_ as exc:
        raise HTTPException(409, detail=str(exc)) from exc


@router.get("/documents", response_model=list[DocumentOut])
async def list_documents(scope: NsEditor, db: Db, asset_id: uuid.UUID | None = None):
    q = (
        select(Document)
        .join(DataAsset, DataAsset.id == Document.asset_id)
        .where(DataAsset.namespace_id == scope.namespace_id)
        .order_by(Document.created_at.desc())
    )
    if asset_id:
        q = q.where(Document.asset_id == asset_id)
    return (await db.scalars(q)).all()


@router.get("/documents/{document_id}", response_model=DocumentDetail)
async def get_document(document_id: uuid.UUID, scope: NsEditor, db: Db, journal: JournalDep):
    doc = await _document(db, journal, scope, document_id)
    out = DocumentDetail.model_validate(doc)
    out.text_preview = (doc.text or "")[:2000] or None
    out.text_chars = len(doc.text or "")
    return out


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: uuid.UUID, scope: NsEditor, db: Db, journal: JournalDep, request: Request
) -> None:
    doc = await _document(db, journal, scope, document_id)
    await service.delete_document(
        db, journal, doc, actor=scope.user,
        documents_dir=request.app.state.settings.documents_dir, namespace_id=scope.namespace_id,
    )  # fmt: skip
