"""``read_doc`` as an MCP server: one whole document by its id, for an answer that needs more than
the passages ``search_docs`` returned.

Order of checks: Namespace (``resolve``, operation ``read``) → the source is bound to the slot
of the call → PDP ``read_doc`` on the source → the slot's class ceiling. A document of another
Namespace, one not granted for ``read``, one of a source outside the slot and a random id all give
the same "not found"; the true reason is only in the audit.
"""

import uuid

from mcp.server.mcpserver import Context, MCPServer

from yorath.control.journal import AuditEventType, Decision
from yorath.control.model import DataAsset, Document
from yorath.enforcement import entities as E
from yorath.enforcement.namespaces import NotFound, ResourceKind, resolve
from yorath.enforcement.pdp import AuthzRequest
from yorath.runtime.rag.search import principal_entity
from yorath.runtime.tools.registry import EXECUTION_META, SLOT_META, ToolDeps
from yorath.runtime.tools.types import Citation, ToolResult

NOT_FOUND = "Document not found."
MAX_CHARS = 20_000  # the whole text of a long document would not fit the context window


def build_read_doc(deps: ToolDeps) -> MCPServer:
    server = MCPServer("yorath-read-doc")

    @server.tool(name="read_doc")
    async def read_doc(ref: str, ctx: Context) -> ToolResult:
        """Read one whole document: ref is the document_id of a search_docs citation. Use it only
        when the passages are not enough."""
        meta = ctx.request_context.meta or {}
        raw = meta.get(EXECUTION_META)
        exec_ctx = deps.contexts(uuid.UUID(str(raw))) if raw else None
        slot = exec_ctx.bindings.slot(str(meta.get(SLOT_META, ""))) if exec_ctx else None
        if exec_ctx is None or slot is None:
            return ToolResult(content="Tool called outside an Execution.", is_error=True)
        try:
            doc_id = uuid.UUID(ref.strip())
        except ValueError:
            return ToolResult(content=NOT_FOUND, is_error=True, meta={"not_found": True})
        audit = exec_ctx.audit_fields()
        async with deps.sessions() as session:
            try:
                doc: Document = await resolve(
                    session, deps.journal, exec_ctx, ResourceKind.DOCUMENT, doc_id, "read"
                )
                # its source passes the same check: the document lives in its Namespace
                asset: DataAsset = await resolve(
                    session, deps.journal, exec_ctx, ResourceKind.DATA_ASSET, doc.asset_id, "read"
                )
            except NotFound:
                return ToolResult(content=NOT_FOUND, is_error=True, meta={"not_found": True})
        if asset.id not in slot.assets:
            # a document of a source the slot is not bound to: as if it did not exist
            await deps.journal.audit(
                AuditEventType.POLICY_DENIED,
                **audit,
                tool="read_doc",
                data_asset_id=asset.id,
                data_class=doc.data_class,
                decision=Decision.DENY,
                reason="source_not_in_slot",
                details={"document_id": str(doc.id), "slot": slot.name},
            )
            return ToolResult(content=NOT_FOUND, is_error=True, meta={"not_found": True})
        decision = deps.pdp.authorize(
            AuthzRequest.build(
                E.principal_ref(exec_ctx.effective_principal),
                "read_doc",
                E.data_asset_ref(asset),
                namespace_id=exec_ctx.namespace_id,
                agent=exec_ctx.agent.name,
                context_class=doc.data_class.rank,
                slot=E.slot_ref(slot),
            ),
            [
                principal_entity(exec_ctx),
                E.agent_entity(exec_ctx.agent, exec_ctx.bindings),
                E.slot_entity(slot),
                E.data_asset_entity(asset),
            ],
        )
        above = doc.data_class.rank > slot.spec.ceiling.rank
        allowed = decision.allowed and not above
        reason = (
            f"document class {doc.data_class.value} is above the slot ceiling"
            if decision.allowed and above
            else decision.reason_text
        )
        ceiling = exec_ctx.runtime_ceiling
        if allowed and ceiling is not None and doc.data_class.rank > ceiling.rank:
            # a workflow outside Yorath: the document stays here, the caller learns why
            await deps.journal.audit(
                AuditEventType.POLICY_DENIED,
                **audit,
                tool="read_doc",
                data_asset_id=asset.id,
                data_class=doc.data_class,
                decision=Decision.DENY,
                reason=f"class {doc.data_class.value} is above the ceiling {ceiling.value} of "
                f"{exec_ctx.card.runtime}",
                details={"code": "runtime_class_exceeded", "document_id": str(doc.id),
                         "slot": slot.name, "withheld": 1, "runtime": exec_ctx.card.runtime},
            )  # fmt: skip
            return ToolResult(
                content="The document is withheld: runtime_class_exceeded.",
                is_error=True,
                meta={"denied": True, "code": "runtime_class_exceeded",
                      "withheld": {"count": 1, "reason": "runtime_class_exceeded"}},
            )  # fmt: skip
        await deps.journal.audit(
            AuditEventType.DATA_ACCESSED if allowed else AuditEventType.POLICY_DENIED,
            **audit,
            tool="read_doc",
            data_asset_id=asset.id,
            data_class=doc.data_class,
            decision=Decision.PERMIT if allowed else Decision.DENY,
            reason=reason,
            details={"document_id": str(doc.id), "reasons": decision.reasons, "slot": slot.name},
        )
        if not allowed:
            # a denied document is not found for the model either: no name, no text
            return ToolResult(content=NOT_FOUND, is_error=True, meta={"not_found": True})
        text = (doc.text or "")[:MAX_CHARS]
        return ToolResult(
            content=f"[1] {doc.filename}:\n{text}",
            data_class=doc.data_class,
            citations=[
                Citation(
                    n=1,
                    document_id=str(doc.id),
                    filename=doc.filename,
                    heading_path="",
                    asset=asset.name,
                    data_class=doc.data_class.value,
                )
            ],  # fmt: skip
            assets_allowed=[asset.name],
            meta={"hits": 1},
        )

    return server
