"""Hybrid search with an access filter before the query: the slot names the sources (decision 48),
the Namespace check keeps the reachable ones, the PDP decides per source, SQL per class up to the
slot ceiling."""

import uuid
from typing import Any, Protocol

from sqlalchemy import Text, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.deployments.bindings import Bindings, BoundSlot
from yorath.control.journal import Journal
from yorath.control.model import (
    Agent,
    AssetKind,
    Chunk,
    DataAsset,
    DataClass,
    Document,
    Principal,
    ServiceAccount,
    User,
)
from yorath.distribution.manifest import RagSettings
from yorath.enforcement import entities as E
from yorath.enforcement.namespaces import bound_assets
from yorath.enforcement.pdp import AuthzRequest, PolicyDecisionPoint
from yorath.runtime.rag.embeddings import EmbeddingClient
from yorath.runtime.rag.fusion import rrf
from yorath.runtime.rag.rerank import NoopReranker, Reranker
from yorath.runtime.rag.search_types import AssetDecision, Hit, SearchResult


def fts_query(config: str, query: str):
    """OR query over lexemes (like BM25 in the spike): websearch_to_tsquery requires all words at
    once."""
    plain = func.cast(func.plainto_tsquery(config, query), Text)
    return func.to_tsquery(config, func.replace(plain, "&", "|"))


def classes_up_to(ceiling: DataClass) -> list[DataClass]:
    return [c for c in DataClass if c.rank <= ceiling.rank]


class SearchScope(Protocol):
    """Who searches: an Execution context, or the owner's debug search."""

    @property
    def namespace_id(self) -> uuid.UUID: ...

    @property
    def effective_principal(self) -> Principal: ...

    @property
    def principal_roles(self) -> frozenset[str]: ...

    @property
    def agent(self) -> Agent: ...

    @property
    def bindings(self) -> Bindings: ...

    def audit_fields(self) -> dict[str, Any]: ...


def principal_entity(scope: SearchScope) -> dict:
    principal = scope.effective_principal
    if isinstance(principal, User):
        return E.user_entity(principal, scope.principal_roles)
    if isinstance(principal, ServiceAccount):
        return E.service_account_entity(principal, scope.agent.name)
    raise TypeError(f"unknown principal kind {principal.kind}")


async def decide_assets(
    session: AsyncSession,
    pdp: PolicyDecisionPoint,
    journal: Journal | None,
    scope: SearchScope,
    slot: BoundSlot,
) -> list[AssetDecision]:
    """A `read_doc` decision for every documents source bound to the slot that the Namespace may
    ``search``; a source outside the slot is not looked at."""
    reachable = await bound_assets(
        session, journal, scope, slot.assets, AssetKind.DOCUMENTS, "search"
    )
    base = [
        principal_entity(scope),
        E.agent_entity(scope.agent, scope.bindings),
        E.slot_entity(slot),
    ]
    entities = base + [E.data_asset_entity(a) for a in reachable]
    decisions: list[AssetDecision] = []
    for asset in reachable:
        req = AuthzRequest.build(
            E.principal_ref(scope.effective_principal),
            "read_doc",
            E.data_asset_ref(asset),
            namespace_id=scope.namespace_id,
            agent=scope.agent.name,
            context_class=asset.data_class.rank,
            slot=E.slot_ref(slot),
        )
        d = pdp.authorize(req, entities)
        decisions.append(
            AssetDecision(asset.id, asset.name, asset.data_class, d.allowed, d.reasons,
                          d.reason_text)
        )  # fmt: skip
    return decisions


async def search(
    session: AsyncSession,
    pdp: PolicyDecisionPoint,
    embed: EmbeddingClient,
    query: str,
    *,
    scope: SearchScope,
    slot: BoundSlot,
    journal: Journal | None,
    params: RagSettings,
    reranker: Reranker | None = None,
) -> SearchResult:
    decisions = await decide_assets(session, pdp, journal, scope, slot)
    allowed_ids = [d.asset_id for d in decisions if d.allowed]
    if not allowed_ids or not query.strip():
        return SearchResult(hits=[], decisions=decisions)
    allowed_classes = classes_up_to(slot.spec.ceiling)
    base = (
        select(Chunk, Document.filename, DataAsset.id)
        .join(Document, Document.id == Chunk.document_id)
        .join(DataAsset, DataAsset.id == Chunk.asset_id)
        .where(Chunk.asset_id.in_(allowed_ids), Chunk.data_class.in_(allowed_classes))
    )

    (qvec,) = await embed.embed([query])
    distance = Chunk.embedding.cosine_distance(qvec).label("distance")
    scored = base.add_columns(distance)
    vec_rows = (await session.execute(scored.order_by(distance).limit(params.candidates))).all()
    tsq = fts_query(params.fts_config, query)
    fts_rows = (
        await session.execute(
            scored.where(Chunk.tsv.op("@@")(tsq))
            .order_by(func.ts_rank(Chunk.tsv, tsq).desc())
            .limit(params.candidates)
        )
    ).all()

    # Relevance is the cosine to the question (calibrated on the spike corpus: on topic ≥ 0.75,
    # off topic ≤ 0.66); full text affects only the order: a nearest neighbor and an OR lexeme
    # match always exist.
    by_id = {
        row[0].id: row
        for row in [*vec_rows, *fts_rows]
        if 1.0 - float(row[3]) >= params.min_similarity
    }
    order = [
        cid
        for cid in rrf([[r[0].id for r in vec_rows], [r[0].id for r in fts_rows]], k=params.rrf_k)
        if cid in by_id
    ]
    names = {d.asset_id: d.name for d in decisions}
    hits: list[Hit] = []
    for rank, chunk_id in enumerate(order[: params.top_k]):
        chunk, filename, asset_id, _ = by_id[chunk_id]
        asset_name = names[asset_id]
        hits.append(
            Hit(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                asset_id=chunk.asset_id,
                asset_name=asset_name,
                filename=filename,
                heading_path=chunk.heading_path,
                text=chunk.text,
                data_class=chunk.data_class,
                score=1.0 / (params.rrf_k + rank + 1),
            )
        )
    hits = await (reranker or NoopReranker()).rerank(query, hits)
    max_class = max((h.data_class for h in hits), key=lambda c: c.rank, default=None)
    return SearchResult(
        hits=hits, decisions=decisions, max_data_class=max_class, query_embedding=qvec
    )
