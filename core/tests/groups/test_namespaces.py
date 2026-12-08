"""Namespaces on a live database (decision 47, criterion 17): isolation by id, grants and
revocation, roles, the journal of a Namespace, policies per Namespace, the check before the PDP."""

import ast
import inspect
import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from tests.fixtures.corpus import MINIMAL_PDF
from tests.fixtures.namespaces import bind, build, ns, run_in, upload
from yorath.control.journal import AuditEvent, AuditEventType
from yorath.control.model import (
    DataAsset,
    DataClass,
    Document,
    Execution,
    Namespace,
    NamespaceMember,
    Policy,
)
from yorath.enforcement import gateway
from yorath.enforcement.gateway import GatewayDenied
from yorath.runtime.llm import ChatMessage, ChatRequest, collect

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]


async def events(session, execution_id, kind: AuditEventType) -> list[AuditEvent]:
    return list(
        (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.execution_id == execution_id, AuditEvent.event_type == kind)
                .order_by(AuditEvent.occurred_at)
            )
        ).all()
    )


# ---- Namespace as the isolation boundary ---------------------------------------------------


async def test_owner_creates_namespace_with_cli(make_app, session, database_url, tmp_path):
    w = await build(session, make_app, tmp_path)
    r = subprocess.run(
        [sys.executable, "-m", "yorath.cli", "namespace", "create", "gamma"],
        cwd=CORE, capture_output=True, text=True,
        env={**os.environ, "YORATH_DATABASE_URL": database_url},
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "gamma: created with the default policy set"
    listed = (await w.owner.get("/namespaces")).json()
    assert [n["name"] for n in listed] == ["alpha", "beta", "default", "gamma", "shared"]
    gamma = next(n for n in listed if n["name"] == "gamma")
    names = (
        await session.scalars(
            select(Policy.name).where(Policy.namespace_id == uuid.UUID(gamma["id"]))
        )
    ).all()
    assert sorted(names) == ["agents", "models", "routes", "users"]
    created = await session.scalar(
        select(AuditEvent).where(
            AuditEvent.event_type == AuditEventType.NAMESPACE_CREATED,
            AuditEvent.namespace_id == uuid.UUID(gamma["id"]),
        )
    )
    assert created.details["name"] == "gamma"
    await w.close()


async def test_member_cannot_create_namespace(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    r = await w.users["alice"].post("/namespaces", json={"name": "delta"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "forbidden"
    assert await session.scalar(select(Namespace).where(Namespace.name == "delta")) is None
    # an admin of a Namespace sees only its own Namespaces, with its roles
    mine = (await w.users["alice"].get("/namespaces")).json()
    assert [(n["name"], n["roles"]) for n in mine] == [("alpha", ["admin"])]
    await w.close()


async def test_resource_without_namespace_is_refused_by_the_database(session):
    with pytest.raises(IntegrityError, match="namespace_id"):
        await session.execute(
            text(
                "insert into data_assets (id, name, kind, data_class) "
                "values (gen_random_uuid(), 'orphan', 'documents', 'internal')"
            )
        )
    await session.rollback()


# ---- access by id only through resolve -----------------------------------------------------


@pytest.mark.covers("INV-NS-1", "INV-NS-3")
async def test_foreign_document_id_is_indistinguishable_from_random(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alpha_doc = w.docs["alpha/contracts"]["id"]
    ctx = await run_in(w.app, session, w.namespaces["beta"])
    tools = w.app.state.tool_gateway
    foreign = await tools.call_tool(ctx, session, "read_doc", {"ref": alpha_doc})
    random = await tools.call_tool(ctx, session, "read_doc", {"ref": str(uuid.uuid4())})
    assert (foreign.content, foreign.is_error, foreign.meta) == (
        "Document not found.", True, {"not_found": True}
    )  # fmt: skip
    assert (random.content, random.is_error, random.meta) == (
        foreign.content, foreign.is_error, foreign.meta
    )  # fmt: skip
    assert "penalty" not in foreign.content and foreign.citations == []
    denied = await events(session, ctx.execution_id, AuditEventType.NAMESPACE_DENIED)
    assert [(e.reason, e.details["resource_kind"], e.details["operation"]) for e in denied] == [
        ("foreign_namespace", "document", "read")
    ]
    assert denied[0].namespace_id == w.namespaces["beta"] and denied[0].data_asset_id is None
    # the foreign source never reached the PDP: no policy decision was recorded for it
    assert await events(session, ctx.execution_id, AuditEventType.POLICY_DENIED) == []
    assert await events(session, ctx.execution_id, AuditEventType.DATA_ACCESSED) == []

    # the admin of beta sees the reason, the kind and nothing of the alpha document
    seen = (await w.users["bob"].get("/journal/events", headers=ns("beta"))).json()
    mine = [e for e in seen if e["event_type"] == "namespace.denied"]
    assert [(e["reason"], e["details"]["resource_kind"]) for e in mine] == [
        ("foreign_namespace", "document")
    ]
    assert mine[0]["data_asset"] is None and "alpha-contract" not in str(mine[0])
    owner_view = (await w.owner.get("/journal/events?namespace=beta")).json()
    assert [e["reason"] for e in owner_view if e["event_type"] == "namespace.denied"] == [
        "foreign_namespace"
    ]
    await w.close()


@pytest.mark.covers("INV-NS-1")
async def test_own_document_passes_namespace_and_pdp_decides(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    ctx = await run_in(w.app, session, w.namespaces["alpha"])
    result = await w.app.state.tool_gateway.call_tool(
        ctx, session, "read_doc", {"ref": w.docs["alpha/contracts"]["id"]}
    )
    assert result.is_error is False and "penalty 7 percent" in result.content
    assert result.data_class is DataClass.CONFIDENTIAL and result.assets_allowed == ["contracts"]
    accessed = await events(session, ctx.execution_id, AuditEventType.DATA_ACCESSED)
    assert [(e.tool, e.reason) for e in accessed] == [
        ("read_doc", "allowed by policy doc-by-role, owner-reads-all")
    ]
    assert await events(session, ctx.execution_id, AuditEventType.NAMESPACE_DENIED) == []
    await w.close()


# ---- grants ----------------------------------------------------------------------------------


async def grant(w, asset_key: str, to: str, operations: list[str]):
    space = asset_key.split("/")[0]
    admin = {"alpha": "alice", "beta": "bob", "shared": "sam"}[space]
    return await w.users[admin].post(
        "/grants", headers=ns(space),
        json={"resource_kind": "data_asset", "resource_id": w.assets[asset_key]["id"],
              "to_namespace": to, "operations": operations},
    )  # fmt: skip


async def search(w, session, space: str, query: str):
    """A new run in the Namespace and one search_docs call."""
    ctx = await run_in(w.app, session, w.namespaces[space])
    result = await w.app.state.tool_gateway.call_tool(ctx, session, "search_docs", {"query": query})
    return ctx, result


REGULATIONS_QUERY = "how fast is every incident reported to the duty officer"


@pytest.mark.covers("INV-NS-2")
async def test_shared_source_reaches_only_the_granted_namespace(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    regulations = w.assets["shared/regulations"]["id"]
    _, before = await search(w, session, "alpha", REGULATIONS_QUERY)
    assert "24 hours" not in before.content and "regulations" not in before.assets_allowed

    r = await grant(w, "shared/regulations", "alpha", ["search", "read"])
    assert r.status_code == 201, r.text
    assert (r.json()["from_namespace"], r.json()["to_namespace"], r.json()["operations"]) == (
        "shared", "alpha", ["read", "search"]
    )  # fmt: skip
    # the grant opens the source; the Deployment of alpha binds it to its slot by id
    bound = await bind(w, "alpha", {"docs": ["contracts", regulations]})
    assert bound["status"] == "active" and bound["bindings"]["docs"] == ["contracts", "regulations"]
    _, alpha = await search(w, session, "alpha", REGULATIONS_QUERY)
    assert "24 hours" in alpha.content and "regulations" in alpha.assets_allowed
    assert alpha.citations[0].asset == "regulations"
    _, beta = await search(w, session, "beta", REGULATIONS_QUERY)
    assert "24 hours" not in beta.content and "regulations" not in beta.assets_allowed
    # stored and indexed once: no copy for alpha
    shared_id = uuid.UUID(regulations)
    assert (
        await session.scalar(
            select(func.count()).select_from(Document).where(Document.asset_id == shared_id)
        )
        == 1
    )
    assert (
        await session.scalar(
            select(func.count()).select_from(DataAsset).where(DataAsset.name == "regulations")
        )
        == 1
    )
    await w.close()


@pytest.mark.covers("INV-NS-2")
async def test_revoked_grant_closes_the_source_on_the_next_call(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    granted = (await grant(w, "shared/regulations", "alpha", ["search", "read"])).json()
    await bind(w, "alpha", {"docs": ["contracts", w.assets["shared/regulations"]["id"]]})
    ctx, live = await search(w, session, "alpha", REGULATIONS_QUERY)
    assert "24 hours" in live.content
    r = await w.users["sam"].delete(f"/grants/{granted['id']}", headers=ns("shared"))
    assert r.status_code == 204
    # the run that is already going: its next call no longer reaches the source
    after = await w.app.state.tool_gateway.call_tool(
        ctx, session, "search_docs", {"query": REGULATIONS_QUERY}
    )
    assert "24 hours" not in after.content and "regulations" not in after.assets_allowed
    denied = await events(session, ctx.execution_id, AuditEventType.NAMESPACE_DENIED)
    assert [(e.reason, e.details["resource_kind"], e.details["operation"]) for e in denied] == [
        ("grant_revoked", "data_asset", "search")
    ]
    listed = (await w.users["sam"].get("/grants", headers=ns("shared"))).json()
    assert [g["revoked_at"] is not None for g in listed] == [True]
    await w.close()


@pytest.mark.covers("INV-NS-2", "INV-NS-1")
async def test_operation_outside_the_grant_is_not_found(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    doc = w.docs["shared/regulations"]["id"]
    first = (await grant(w, "shared/regulations", "alpha", ["search", "read"])).json()
    await bind(w, "alpha", {"docs": ["contracts", w.assets["shared/regulations"]["id"]]})
    ctx = await run_in(w.app, session, w.namespaces["alpha"])
    # the grant is replaced by one without read: the same id is not found for read_doc
    await w.users["sam"].delete(f"/grants/{first['id']}", headers=ns("shared"))
    assert (await grant(w, "shared/regulations", "alpha", ["search"])).status_code == 201
    result = await w.app.state.tool_gateway.call_tool(ctx, session, "read_doc", {"ref": doc})
    assert (result.content, result.is_error) == ("Document not found.", True)
    denied = await events(session, ctx.execution_id, AuditEventType.NAMESPACE_DENIED)
    assert [(e.reason, e.details["operation"]) for e in denied] == [("grant_missing", "read")]
    # with read in a new grant the same id opens: the grant, not the id, decides
    listed = (await w.users["sam"].get("/grants", headers=ns("shared"))).json()
    live = next(g for g in listed if g["revoked_at"] is None)
    await w.users["sam"].delete(f"/grants/{live['id']}", headers=ns("shared"))
    assert (await grant(w, "shared/regulations", "alpha", ["search", "read"])).status_code == 201
    opened = await w.app.state.tool_gateway.call_tool(ctx, session, "read_doc", {"ref": doc})
    assert opened.is_error is False and "24 hours" in opened.content
    await w.close()


@pytest.mark.covers("INV-NS-6")
async def test_model_without_grant_is_refused_before_the_provider(
    make_app, session, tmp_path, backends
):
    w = await build(session, make_app, tmp_path)
    request = ChatRequest(model="local/default", messages=[ChatMessage(role="user", content="hi")])
    ctx = await run_in(w.app, session, w.namespaces["beta"])
    answer = await collect(w.app.state.model_gateway.chat(ctx, session, request))
    assert answer.text and len(backends.chat) == 1  # anchor: with the grant the call goes
    # the owner revokes the installation model from beta: the next call of the same run is
    # refused before the provider
    r = await w.owner.delete(f"/grants/{w.model_grants['beta']['id']}")
    assert r.status_code == 204, r.text
    with pytest.raises(GatewayDenied) as denied:
        await collect(w.app.state.model_gateway.chat(ctx, session, request))
    assert denied.value.code == "model_not_granted" and len(backends.chat) == 1
    reasons = await events(session, ctx.execution_id, AuditEventType.NAMESPACE_DENIED)
    assert [(e.reason, e.details["resource_kind"]) for e in reasons] == [
        ("grant_revoked", "model_resource")
    ]
    # an admin of a Namespace cannot grant an installation model
    model_id = await session.scalar(
        text("select id from model_resources where name = 'local/default'")
    )
    r = await w.users["alice"].post(
        "/grants", headers=ns("alpha"),
        json={"resource_kind": "model_resource", "resource_id": str(model_id),
              "to_namespace": "alpha", "operations": ["invoke"]},
    )  # fmt: skip
    assert r.status_code == 403
    await w.close()


# ---- roles -----------------------------------------------------------------------------------


@pytest.mark.covers("INV-NS-5", "INV-NS-4")
async def test_admin_of_one_namespace_gets_403_in_another(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    assert (await alice.get("/data/assets", headers=ns("alpha"))).status_code == 200
    for path in ("/data/assets", "/data/documents", "/journal/events", "/policies", "/grants"):
        r = await alice.get(path, headers=ns("beta"))
        assert (r.status_code, r.json()["detail"]) == (403, "forbidden"), path
    assert (await alice.get("/namespaces/beta/members")).status_code == 403
    # a plain member of alpha (no roles) uses its agents but sees neither data nor journal
    created = await w.owner.post(
        "/users", headers=ns("alpha"),
        json={"login": "mia", "password": "mia-pass-1", "display_name": "Mia"},
    )  # fmt: skip
    assert created.status_code == 201
    row = await session.get(
        NamespaceMember, (w.namespaces["alpha"], uuid.UUID(created.json()["id"]))
    )
    assert row is not None and row.roles == []
    await w.close()


@pytest.mark.covers("INV-NS-5")
async def test_editor_uploads_but_cannot_create_source_or_grant(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    eve = w.users["eve"]
    r = await upload(eve, "alpha", w.assets["alpha/contracts"]["id"], "annex.md", "# Annex\n\nB")
    assert r.status_code == 201 and r.json()["status"] == "parsed"
    r = await eve.post(
        "/data/assets", headers=ns("alpha"), json={"name": "x", "data_class": "public"}
    )
    assert r.status_code == 403
    r = await eve.post(
        "/grants", headers=ns("alpha"),
        json={"resource_kind": "data_asset", "resource_id": w.assets["alpha/contracts"]["id"],
              "to_namespace": "beta", "operations": ["search"]},
    )  # fmt: skip
    assert r.status_code == 403
    assert (await eve.get("/journal/events", headers=ns("alpha"))).status_code == 403
    assert await session.scalar(select(DataAsset).where(DataAsset.name == "x")) is None
    await w.close()


async def test_admin_adds_editor_and_audit_names_roles_and_actor(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    created = await w.owner.post(
        "/users", headers=ns("beta"),
        json={"login": "noah", "password": "noah-pass-1", "display_name": "Noah"},
    )  # fmt: skip
    r = await w.users["alice"].put("/namespaces/alpha/members/noah", json={"roles": ["editor"]})
    assert r.status_code == 200 and r.json()["roles"] == ["editor"]
    noah = uuid.UUID(created.json()["id"])
    assert (await session.get(NamespaceMember, (w.namespaces["alpha"], noah))).roles == ["editor"]
    alice_id = await session.scalar(text("select principal_id from users where login = 'alice'"))
    added = (
        await session.scalars(
            select(AuditEvent).where(
                AuditEvent.event_type == AuditEventType.NAMESPACE_MEMBER_ADDED,
                AuditEvent.namespace_id == w.namespaces["alpha"],
                AuditEvent.actor_principal_id == alice_id,
            )
        )
    ).all()
    assert [(e.details["login"], e.details["roles"]) for e in added] == [("noah", ["editor"])]
    r = await w.users["alice"].put("/namespaces/alpha/members/noah", json={"roles": ["boss"]})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_role"
    await w.close()


# ---- data of a Namespace ---------------------------------------------------------------------


async def test_source_lives_in_its_namespace_and_names_repeat(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alpha = (await w.users["alice"].get("/data/assets", headers=ns("alpha"))).json()
    beta = (await w.users["bob"].get("/data/assets", headers=ns("beta"))).json()
    assert [a["name"] for a in alpha] == ["contracts"] and [a["name"] for a in beta] == [
        "contracts"
    ]
    assert alpha[0]["id"] != beta[0]["id"] and alpha[0]["documents"] == 1
    assert alpha[0]["data_class"] == "confidential"
    # its rules reach the PDP as allowed_roles of the source entity
    row = await session.get(DataAsset, uuid.UUID(alpha[0]["id"]))
    from yorath.enforcement import entities as E

    assert E.data_asset_entity(row)["attrs"]["allowed_roles"] == ["owner", "member"]
    # a second source with a taken name inside one Namespace is refused
    r = await w.users["alice"].post(
        "/data/assets", headers=ns("alpha"), json={"name": "contracts", "data_class": "public"}
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "name_taken"
    await w.close()


async def test_editor_uploads_pdf_with_audit_in_its_namespace(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    asset = w.assets["alpha/contracts"]["id"]
    r = await w.users["eve"].post(
        f"/data/assets/{asset}/documents", headers=ns("alpha"),
        files={"file": ("terms.pdf", MINIMAL_PDF, "application/pdf")},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    doc = r.json()
    assert (doc["status"], doc["data_class"]) == ("parsed", "confidential")
    uploaded = (
        await session.scalars(
            select(AuditEvent).where(
                AuditEvent.event_type == AuditEventType.DOCUMENT_UPLOADED,
                AuditEvent.namespace_id == w.namespaces["alpha"],
            )
        )
    ).all()
    assert "terms.pdf" in [e.details["filename"] for e in uploaded]
    low = await w.users["eve"].post(
        f"/data/assets/{asset}/documents", headers=ns("alpha"), data={"data_class": "public"},
        files={"file": ("low.md", b"# Low\n\nx", "text/markdown")},
    )  # fmt: skip
    assert low.status_code == 422 and low.json()["detail"]["code"] == "class_below_asset"
    again = await w.users["eve"].post(
        f"/data/assets/{asset}/documents", headers=ns("alpha"),
        files={"file": ("terms.pdf", MINIMAL_PDF, "application/pdf")},
    )  # fmt: skip
    assert again.status_code == 409 and again.json()["detail"]["document_id"] == doc["id"]
    await w.close()


@pytest.mark.covers("INV-NS-1")
async def test_editor_of_beta_cannot_reach_alpha_source(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    await w.owner.post(
        "/users", headers=ns("beta"),
        json={"login": "leo", "password": "leo-pass-1", "display_name": "Leo"},
    )  # fmt: skip
    await w.owner.put("/namespaces/beta/members/leo", json={"roles": ["editor"]})
    from tests.fixtures.namespaces import client

    leo = client(w.app)
    await leo.post("/auth/login", json={"login": "leo", "password": "leo-pass-1"})
    alpha_asset = w.assets["alpha/contracts"]["id"]
    foreign = await upload(leo, "beta", alpha_asset, "x.md", "# X\n\nleak")
    missing = await upload(leo, "beta", str(uuid.uuid4()), "x.md", "# X\n\nleak")
    assert (foreign.status_code, foreign.json()) == (404, {"detail": "asset_not_found"})
    assert (missing.status_code, missing.json()) == (foreign.status_code, foreign.json())
    assert await session.scalar(select(Document).where(Document.filename == "x.md")) is None
    doc = w.docs["alpha/contracts"]["id"]
    for method in ("get", "delete"):
        r = await getattr(leo, method)(f"/data/documents/{doc}", headers=ns("beta"))
        assert (r.status_code, r.json()) == (404, {"detail": "document_not_found"})
    assert await session.get(Document, uuid.UUID(doc)) is not None
    await leo.aclose()
    await w.close()


# ---- journal ---------------------------------------------------------------------------------


@pytest.mark.covers("INV-NS-4")
async def test_admin_journal_shows_only_its_namespace(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alpha_run = await run_in(w.app, session, w.namespaces["alpha"])
    beta_run = await run_in(w.app, session, w.namespaces["beta"])
    for ctx in (alpha_run, beta_run):
        await gateway.finish(ctx, session, w.app.state.journal, ctx.execution.status)
    seen = (await w.users["alice"].get("/journal/events?limit=200", headers=ns("alpha"))).json()
    assert seen and {e["namespace"] for e in seen} == {"alpha"}
    ids = {e["execution_id"] for e in seen if e["execution_id"]}
    assert str(alpha_run.execution_id) in ids and str(beta_run.execution_id) not in ids
    own = await w.users["alice"].get(
        f"/journal/executions/{alpha_run.execution_id}", headers=ns("alpha")
    )
    assert own.status_code == 200 and own.json()["chain"][0]["id"] == str(alpha_run.execution_id)
    foreign = await w.users["alice"].get(
        f"/journal/executions/{beta_run.execution_id}", headers=ns("alpha")
    )
    missing = await w.users["alice"].get(f"/journal/executions/{uuid.uuid4()}", headers=ns("alpha"))
    assert (foreign.status_code, foreign.json()) == (404, {"detail": "execution_not_found"})
    assert (missing.status_code, missing.json()) == (foreign.status_code, foreign.json())
    # the owner sees every Namespace and filters by one
    everything = (await w.owner.get("/journal/events?limit=200")).json()
    assert {"alpha", "beta", "default"} <= {e["namespace"] for e in everything}
    only_beta = (await w.owner.get("/journal/events?limit=200&namespace=beta")).json()
    assert only_beta and {e["namespace"] for e in only_beta} == {"beta"}
    assert (await w.owner.get(f"/journal/executions/{beta_run.execution_id}")).status_code == 200
    execution = await session.get(Execution, beta_run.execution_id)
    assert execution.namespace_id == w.namespaces["beta"]
    assert execution.deployment_id == beta_run.deployment.id
    await w.close()


# ---- policies of a Namespace -----------------------------------------------------------------


@pytest.mark.covers("INV-NS-3")
async def test_policy_change_in_alpha_does_not_touch_beta(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    users = (await w.users["alice"].get("/policies", headers=ns("alpha"))).json()
    users_cedar = next(p["cedar"] for p in users if p["name"] == "users")
    r = await w.users["alice"].put(
        "/policies/users", headers=ns("alpha"), json={"cedar": users_cedar, "enabled": False}
    )
    assert r.status_code == 200 and r.json()["enabled"] is False
    query = {"query": "contract penalty"}
    alpha = await run_in(w.app, session, w.namespaces["alpha"])
    denied = await w.app.state.tool_gateway.call_tool(alpha, session, "search_docs", query)
    assert denied.is_error and "denied by policy" in denied.content
    assert denied.meta["reasons"] == []  # no permitting policy left in alpha
    beta = await run_in(w.app, session, w.namespaces["beta"])
    allowed = await w.app.state.tool_gateway.call_tool(beta, session, "search_docs", query)
    assert allowed.is_error is False and "beta service contract" in allowed.content
    beta_rows = (await w.users["bob"].get("/policies", headers=ns("beta"))).json()
    assert {p["name"]: p["enabled"] for p in beta_rows}["users"] is True
    await w.close()


# ---- the main invariant: every read by id of a Namespace resource goes through resolve -----

# path parameters that name a Namespace resource, and the resolve kind they need
ID_PARAMS = {
    "asset_id", "document_id", "execution_id", "deployment_id", "connection_id", "provider_id",
    "operation_id",
}  # fmt: skip


def _calls(fn) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    return {
        n.func.id if isinstance(n.func, ast.Name) else n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, (ast.Name, ast.Attribute))
    }


def _reaches_resolve(fn, depth: int = 2) -> bool:
    called = _calls(fn)
    if "resolve" in called:
        return True
    if depth == 0:
        return False
    module = sys.modules[fn.__module__]
    return any(
        _reaches_resolve(getattr(module, name), depth - 1)
        for name in called
        if inspect.isfunction(getattr(module, name, None))
    )


@pytest.mark.covers("INV-NS-1")
def test_every_handler_with_a_resource_id_reads_through_resolve(app):
    from fastapi import APIRouter

    assert app.routes  # importing the app registers every router module
    routers = {
        id(v): v
        for m in list(sys.modules.values())
        if (getattr(m, "__name__", "") or "").startswith("yorath.")
        for v in vars(m).values()
        if isinstance(v, APIRouter)
    }
    handlers = [
        (route.path, route.endpoint)
        for router in routers.values()
        for route in router.routes
        if ID_PARAMS & set(getattr(route, "param_convertors", {}))
    ]
    # anchor: the handlers that take such an id are there (data, documents, journal)
    assert {p for p, _ in handlers} >= {
        "/data/assets/{asset_id}",
        "/data/assets/{asset_id}/documents",
        "/data/documents/{document_id}",
        "/journal/executions/{execution_id}",
        "/deployments/{deployment_id}",
        "/deployments/{deployment_id}/bindings",
        "/deployments/{deployment_id}/activate",
        "/connections/{connection_id}",
        "/connections/{connection_id}/enabled",
        "/tools/providers/{provider_id}",
        "/tools/providers/{provider_id}/refresh",
        "/tools/operations/{operation_id}/confirm",
    }
    bypass = sorted(p for p, fn in handlers if not _reaches_resolve(fn))
    assert bypass == []
    # and the tool that takes a document id from the model
    from yorath.runtime.tools import read_doc

    assert "resolve" in inspect.getsource(read_doc)
    assert "session.get(" not in inspect.getsource(read_doc)
