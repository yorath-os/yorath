"""Deployments on a live database (decision 48, criterion 17): slots of a revision, bindings in a
Namespace, the activation check and its codes, recheck after a revoked grant, a new revision or a
disabled source, the run permissions taken only from the bindings."""

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from tests.fixtures.corpus import AGENTS_DIR, write
from tests.fixtures.namespaces import (
    AGENT,
    AGENT_MD,
    bind,
    build,
    grant_model,
    ns,
    run_in,
    upload,
)
from tests.fixtures.world import ask, event, external_chat, read_sse, register_model
from yorath.control.agents.loader import AgentFileError, sync_agents_dir
from yorath.control.journal import AuditEvent, AuditEventType
from yorath.control.model import (
    Agent,
    AgentRevision,
    DataClass,
    Deployment,
    Execution,
    ExecutionStatus,
    ModelProvider,
    ModelResource,
    User,
)
from yorath.enforcement.gateway import GatewayError
from yorath.runtime.llm import ChatMessage, ChatRequest, collect

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]

HELPER = "helper"
HELPER_MD = """---
name: helper
description: Answers from documents and the staff table
runtime: native
mode: delegated
requires:
  docs: {kind: data, operations: [search], max_class: internal, optional: true}
  records: {kind: data, operations: [query], max_class: internal, optional: true}
  model: {kind: model, max_class: internal}
triggers: [chat]
---
Answer briefly.
"""
STAFF_CSV = (
    "employee_id,full_name,department,manager_id,vacation_days_left\n"
    "E001,Peter Miller,Engineering,,12\n"
)
HI = [ChatMessage(role="user", content="hi")]


async def audit(session, kind: AuditEventType) -> list[AuditEvent]:
    return list(
        (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.event_type == kind)
                .order_by(AuditEvent.occurred_at)
            )
        ).all()
    )


async def create(api: AsyncClient, space: str, agent: str, bindings: dict) -> dict:
    r = await api.post(
        "/deployments", headers=ns(space), json={"agent": agent, "bindings": bindings}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def activate(api: AsyncClient, space: str, deployment_id: str):
    return await api.post(f"/deployments/{deployment_id}/activate", headers=ns(space))


async def asset(api: AsyncClient, space: str, name: str, cls: str, kind: str = "documents"):
    r = await api.post(
        "/data/assets", headers=ns(space),
        json={"name": name, "data_class": cls, "kind": kind,
              "access_rules": {"roles": ["owner", "member"], "departments": []}},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


# ---- slots of a revision ------------------------------------------------------------------------


async def test_revision_has_slots_and_a_removed_field_is_refused(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    agents = (await w.owner.get("/agents", headers=ns("alpha"))).json()
    reader = next(a for a in agents if a["name"] == AGENT)
    assert reader["revision"]["card"]["requires"] == {
        "docs": {"kind": "data", "operations": ["search", "read"], "max_class": "restricted",
                 "optional": False},
        "model": {"kind": "model", "operations": [], "max_class": "restricted",
                  "optional": False},
    }  # fmt: skip
    rev = await session.scalar(select(AgentRevision).where(AgentRevision.path == f"{AGENT}.md"))
    assert set(rev.front_matter["requires"]) == {"docs", "model"}

    old = tmp_path / "old"
    old.mkdir()
    text = AGENT_MD.replace(f"name: {AGENT}", "name: old-reader").replace(
        "triggers: [chat]", "triggers: [chat]\ndata: [team-docs]"
    )
    write(old, "old-reader.md", text)
    with pytest.raises(AgentFileError) as refused:
        await sync_agents_dir(session, old)
    assert str(refused.value).startswith(f"{old / 'old-reader.md'}: Value error, field 'data'")
    await session.rollback()
    assert await session.scalar(select(Agent).where(Agent.name == "old-reader")) is None
    await w.close()


# ---- one revision, many Namespaces -------------------------------------------------------------


@pytest.mark.covers("INV-DEP-1", "INV-DEP-4")
async def test_one_revision_in_two_namespaces_searches_its_own_source(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    rows = (
        await session.scalars(
            select(Deployment).where(
                Deployment.id.in_([uuid.UUID(i) for i in w.deployments.values()])
            )
        )
    ).all()
    assert len(rows) == 2 and len({d.agent_revision_id for d in rows}) == 1
    tools = w.app.state.tool_gateway
    alpha = await run_in(w.app, session, w.namespaces["alpha"])
    beta = await run_in(w.app, session, w.namespaces["beta"])
    query = {"query": "contract penalty renewed"}
    in_alpha = await tools.call_tool(alpha, session, "search_docs", query)
    in_beta = await tools.call_tool(beta, session, "search_docs", query)
    assert "alpha supply contract" in in_alpha.content and "beta" not in in_alpha.content
    assert "beta service contract" in in_beta.content and "alpha" not in in_beta.content
    assert [c.filename for c in in_alpha.citations] == ["alpha-contract.md"]
    assert [c.filename for c in in_beta.citations] == ["beta-contract.md"]
    await w.close()


@pytest.mark.covers("INV-DEP-4", "INV-DEP-1")
async def test_model_change_in_beta_leaves_alpha_alone(make_app, session, tmp_path, backends):
    w = await build(session, make_app, tmp_path, extra={HELPER: HELPER_MD})
    await register_model(
        session, "openrouter/default", ModelProvider.OPENROUTER, "openai/x",
        [DataClass.PUBLIC, DataClass.INTERNAL],
    )  # fmt: skip
    await w.app.state.secrets.put("openrouter_api_key", "sk-or-test")
    openrouter = await session.scalar(
        select(ModelResource.id).where(ModelResource.name == "openrouter/default")
    )
    r = await w.owner.post(
        "/grants",
        json={"resource_kind": "model_resource", "resource_id": str(openrouter),
              "to_namespace": "beta", "operations": ["invoke"]},
    )  # fmt: skip
    assert r.status_code == 201
    ids = {}
    for space in ("alpha", "beta"):
        d = await create(w.owner, space, HELPER, {"model": ["local/default"]})
        assert (await activate(w.owner, space, d["id"])).json()["status"] == "active"
        ids[space] = d["id"]
    r = await w.users["bob"].put(
        f"/deployments/{ids['beta']}/bindings", headers=ns("beta"),
        json={"bindings": {"model": ["openrouter/default"]}},
    )  # fmt: skip
    assert r.status_code == 200 and r.json()["bindings"]["model"] == ["openrouter/default"]

    beta = await run_in(w.app, session, w.namespaces["beta"], agent=HELPER)
    await collect(w.app.state.model_gateway.chat(beta, session, ChatRequest(messages=HI)))
    alpha = await run_in(w.app, session, w.namespaces["alpha"], agent=HELPER)
    await collect(w.app.state.model_gateway.chat(alpha, session, ChatRequest(messages=HI)))
    assert [c["body"]["model"] for c in backends.openrouter] == ["openai/x"]  # beta's run
    assert [c["model"] for c in backends.chat] == ["fake-chat"]  # alpha's run, on Ollama
    assert (alpha.model.name, beta.model.name) == ("local/default", "openrouter/default")
    await w.close()


@pytest.mark.covers("INV-DEP-4")
async def test_admin_of_alpha_cannot_touch_the_deployment_of_beta(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    beta_id = w.deployments["beta"]
    alice = w.users["alice"]
    body = {"bindings": {"docs": []}}
    foreign = await alice.put(f"/deployments/{beta_id}/bindings", headers=ns("alpha"), json=body)
    missing = await alice.put(
        f"/deployments/{uuid.uuid4()}/bindings", headers=ns("alpha"), json=body
    )
    assert (foreign.status_code, foreign.json()) == (404, {"detail": "deployment_not_found"})
    assert (missing.status_code, missing.json()) == (foreign.status_code, foreign.json())
    assert (await alice.get(f"/deployments/{beta_id}", headers=ns("beta"))).status_code == 403
    seen = (await w.owner.get(f"/deployments/{beta_id}", headers=ns("beta"))).json()
    assert seen["bindings"] == {"docs": ["contracts"], "model": ["local/default"]}
    denied = await audit(session, AuditEventType.NAMESPACE_DENIED)
    assert [(e.reason, e.details["resource_kind"]) for e in denied] == [
        ("foreign_namespace", "deployment")
    ]
    await w.close()


@pytest.mark.covers("INV-DEP-4")
async def test_second_deployment_of_an_agent_in_a_namespace_is_refused(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    r = await w.owner.post("/deployments", headers=ns("alpha"), json={"agent": AGENT})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "deployment_exists"
    count = await session.scalar(
        select(func.count())
        .select_from(Deployment)
        .where(Deployment.namespace_id == w.namespaces["alpha"])
    )
    assert count == 1
    await w.close()


# ---- the activation check ---------------------------------------------------------------------


@pytest.mark.covers("INV-DEP-3")
async def test_activation_check_names_slot_code_and_what_is_missing(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path, extra={HELPER: HELPER_MD})
    await grant_model(w.owner, session, "shared")
    regulations = w.assets["shared/regulations"]["id"]

    draft = await create(w.owner, "shared", AGENT, {"model": ["local/default"]})
    r = await activate(w.owner, "shared", draft["id"])
    assert r.status_code == 422 and r.json()["detail"]["problems"] == [
        {"slot": "docs", "code": "slot_unbound", "detail": "slot docs is not bound"}
    ]
    assert (await w.owner.get(f"/deployments/{draft['id']}", headers=ns("shared"))).json()[
        "status"
    ] == "draft"

    # a source of another Namespace without a grant: the code, never its name
    foreign = await create(w.owner, "beta", HELPER, {"docs": [w.assets["alpha/contracts"]["id"]],
                                                       "model": ["local/default"]})  # fmt: skip
    r = await activate(w.owner, "beta", foreign["id"])
    assert r.json()["detail"]["problems"] == [
        {"slot": "docs", "code": "resource_not_in_namespace",
         "detail": "the bound source is neither in this Namespace nor granted to it"}
    ]  # fmt: skip
    assert foreign["bindings"]["docs"] == [w.assets["alpha/contracts"]["id"]]  # shown by id only

    # a confidential source in a slot with an internal ceiling
    above = await create(
        w.owner, "alpha", HELPER, {"docs": ["contracts"], "model": ["local/default"]}
    )
    r = await activate(w.owner, "alpha", above["id"])
    assert r.json()["detail"]["problems"] == [
        {"slot": "docs", "code": "class_above_slot",
         "detail": "source contracts is confidential, above the slot ceiling internal"}
    ]  # fmt: skip

    # the default model does not allow the class of the data slots
    await register_model(
        session, "local/small", ModelProvider.OLLAMA, "fake-small",
        [DataClass.PUBLIC, DataClass.INTERNAL],
    )  # fmt: skip
    small_id = await session.scalar(
        select(ModelResource.id).where(ModelResource.name == "local/small")
    )
    r = await w.owner.post(
        "/grants",
        json={"resource_kind": "model_resource", "resource_id": str(small_id),
              "to_namespace": "shared", "operations": ["invoke"]},
    )  # fmt: skip
    assert r.status_code == 201
    staff = await asset(w.users["sam"], "shared", "staff", "internal", kind="records")
    r = await w.owner.put(
        f"/deployments/{draft['id']}/bindings", headers=ns("shared"),
        json={"bindings": {"docs": [regulations, "staff"], "model": ["local/small"]}},
    )  # fmt: skip
    assert r.status_code == 200
    r = await activate(w.owner, "shared", draft["id"])
    assert r.json()["detail"]["problems"] == [
        {"slot": "docs", "code": "operation_not_supported",
         "detail": "source staff holds records and does not support search"},
        {"slot": "docs", "code": "operation_not_supported",
         "detail": "source staff holds records and does not support read"},
        {"slot": "model", "code": "model_class_too_low",
         "detail": "default model local/small allows up to internal, the slots need restricted"},
    ]  # fmt: skip
    assert staff["kind"] == "records"
    # a disabled source
    await w.users["sam"].patch(
        f"/data/assets/{regulations}", headers=ns("shared"), json={"enabled": False}
    )
    r = await w.owner.post(f"/deployments/{draft['id']}/check", headers=ns("shared"))
    assert {
        "slot": "docs",
        "code": "resource_disabled",
        "detail": "source regulations is disabled",
    } in r.json()["problems"]
    await w.close()


@pytest.mark.covers("INV-DEP-3")
async def test_successful_activation_puts_the_agent_in_the_chat_of_the_namespace(
    make_app, session, tmp_path
):
    w = await build(session, make_app, tmp_path)
    await grant_model(w.owner, session, "shared")
    sam = w.users["sam"]
    assert AGENT not in [
        a["name"] for a in (await sam.get("/chat/agents", headers=ns("shared"))).json()
    ]
    d = await create(sam, "shared", AGENT, {"docs": ["regulations"], "model": ["local/default"]})
    assert d["status"] == "draft" and d["problems"] == []
    r = await activate(sam, "shared", d["id"])
    assert r.status_code == 200 and r.json()["status"] == "active"
    listed = (await sam.get("/chat/agents", headers=ns("shared"))).json()
    assert AGENT in [a["name"] for a in listed]
    activated = [
        e for e in await audit(session, AuditEventType.DEPLOYMENT_ACTIVATED)
        if e.details["deployment_id"] == d["id"]
    ]  # fmt: skip
    assert [(e.details["revision"], e.details["bindings"]) for e in activated] == [
        (1, {"docs": ["regulations"], "model": ["local/default"]})
    ]
    assert activated[0].namespace_id == w.namespaces["shared"]
    sam = await session.scalar(select(User).where(User.login == "sam"))
    assert activated[0].actor_principal_id == sam.id
    await w.close()


# ---- recheck of an active Deployment ----------------------------------------------------------


@pytest.mark.covers("INV-DEP-2")
async def test_revoked_grant_degrades_and_a_new_run_is_a_config_error(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    r = await w.users["sam"].post(
        "/grants", headers=ns("shared"),
        json={"resource_kind": "data_asset", "resource_id": w.assets["shared/regulations"]["id"],
              "to_namespace": "alpha", "operations": ["search", "read"]},
    )  # fmt: skip
    granted = r.json()
    bound = await bind(w, "alpha", {"docs": ["contracts", w.assets["shared/regulations"]["id"]]})
    assert bound["status"] == "active"
    assert (await run_in(w.app, session, w.namespaces["alpha"])).execution.status is (
        ExecutionStatus.RUNNING
    )  # anchor: a run starts
    await w.users["sam"].delete(f"/grants/{granted['id']}", headers=ns("shared"))

    seen = (await w.owner.get(f"/deployments/{w.deployments['alpha']}", headers=ns("alpha"))).json()
    assert seen["status"] == "degraded"
    assert [(p["slot"], p["code"]) for p in seen["problems"]] == [
        ("docs", "operation_not_granted"), ("docs", "operation_not_granted")
    ]  # fmt: skip
    assert seen["problems"][0]["detail"] == (
        "the grant of source regulations to this Namespace was revoked (slot needs search)"
    )
    degraded = await audit(session, AuditEventType.DEPLOYMENT_DEGRADED)
    assert [e.namespace_id for e in degraded] == [w.namespaces["alpha"]]
    before = await session.scalar(select(func.count()).select_from(Execution))
    with pytest.raises(GatewayError) as refused:
        await run_in(w.app, session, w.namespaces["alpha"])
    assert refused.value.code == "config_error" and "docs: operation_not_granted" in str(
        refused.value
    )
    failed = await session.scalar(select(Execution).order_by(Execution.created_at.desc()).limit(1))
    assert await session.scalar(select(func.count()).select_from(Execution)) == before + 1
    assert failed.status is ExecutionStatus.CONFIG_ERROR
    # beta is not affected
    assert (await run_in(w.app, session, w.namespaces["beta"])).execution.status is (
        ExecutionStatus.RUNNING
    )
    # a new grant: active again without a new Deployment
    await w.users["sam"].post(
        "/grants", headers=ns("shared"),
        json={"resource_kind": "data_asset", "resource_id": w.assets["shared/regulations"]["id"],
              "to_namespace": "alpha", "operations": ["search", "read"]},
    )  # fmt: skip
    again = (
        await w.owner.get(f"/deployments/{w.deployments['alpha']}", headers=ns("alpha"))
    ).json()
    assert (again["id"], again["status"], again["problems"]) == (
        w.deployments["alpha"],
        "active",
        [],
    )
    await w.close()


@pytest.mark.covers("INV-DEP-2")
async def test_new_revision_follows_with_latest_and_pinned_stays(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    r = await w.owner.patch(
        f"/deployments/{w.deployments['beta']}", headers=ns("beta"),
        json={"revision_policy": "pinned"},
    )  # fmt: skip
    assert r.status_code == 200 and r.json()["revision_policy"] == "pinned"
    path = w.app.state.settings.agents_dir / f"{AGENT}.md"
    path.write_text(
        AGENT_MD.replace(
            "  model:", "  notes: {kind: data, operations: [search], max_class: internal}\n  model:"
        ),
        encoding="utf-8",
    )
    await sync_agents_dir(session, w.app.state.settings.agents_dir)
    alpha = (
        await w.owner.get(f"/deployments/{w.deployments['alpha']}", headers=ns("alpha"))
    ).json()
    assert (alpha["status"], alpha["revision_no"], alpha["latest_revision_no"]) == (
        "degraded",
        2,
        2,
    )
    assert alpha["problems"] == [
        {"slot": "notes", "code": "slot_unbound", "detail": "slot notes is not bound"}
    ]
    beta = (await w.owner.get(f"/deployments/{w.deployments['beta']}", headers=ns("beta"))).json()
    assert (beta["status"], beta["revision_no"], beta["latest_revision_no"]) == ("active", 1, 2)
    assert "notes" not in beta["requires"]
    memo = await asset(w.users["alice"], "alpha", "memo", "internal")
    assert memo["name"] == "memo"
    fixed = await bind(w, "alpha", {"notes": ["memo"]})
    assert (fixed["status"], fixed["revision_no"], fixed["problems"]) == ("active", 2, [])
    await w.close()


@pytest.mark.covers("INV-DEP-5", "INV-DEP-3")
async def test_grant_does_not_raise_the_class_ceiling(make_app, session, tmp_path):
    """A source of shared, confidential, granted to alpha: an internal slot cannot take it, and a
    source that grows above the slot ceiling after activation degrades the Deployment and is not
    searched any more."""
    w = await build(session, make_app, tmp_path, extra={HELPER: HELPER_MD})
    sam = w.users["sam"]
    secret = await asset(sam, "shared", "board", "confidential")
    await upload(
        sam, "shared", secret["id"], "board.md", "# Board\n\nThe board approved the merger plan.\n"
    )
    regulations = w.assets["shared/regulations"]["id"]
    for source in (secret["id"], regulations):
        r = await sam.post(
            "/grants", headers=ns("shared"),
            json={"resource_kind": "data_asset", "resource_id": source, "to_namespace": "alpha",
                  "operations": ["search"]},
        )  # fmt: skip
        assert r.status_code == 201
    await w.app.state.indexer.wait_all()
    d = await create(w.owner, "alpha", HELPER, {"docs": [secret["id"]], "model": ["local/default"]})
    r = await activate(w.owner, "alpha", d["id"])
    assert r.status_code == 422 and r.json()["detail"]["problems"] == [
        {"slot": "docs", "code": "class_above_slot",
         "detail": "source board is confidential, above the slot ceiling internal"}
    ]  # fmt: skip
    # the internal granted source fits: active, and the search reaches it
    await w.owner.put(
        f"/deployments/{d['id']}/bindings", headers=ns("alpha"),
        json={"bindings": {"docs": [regulations]}},
    )  # fmt: skip
    assert (await activate(w.owner, "alpha", d["id"])).json()["status"] == "active"
    ctx = await run_in(w.app, session, w.namespaces["alpha"], agent=HELPER)
    query = {"query": "how fast is every incident reported to the duty officer"}
    found = await w.app.state.tool_gateway.call_tool(ctx, session, "search_docs", query)
    assert "24 hours" in found.content and found.data_class is DataClass.INTERNAL
    # its owner raises the class: the grant gives no clearance, the slot ceiling still holds
    r = await sam.patch(
        f"/data/assets/{regulations}", headers=ns("shared"), json={"data_class": "confidential"}
    )
    assert r.status_code == 200
    seen = (await w.owner.get(f"/deployments/{d['id']}", headers=ns("alpha"))).json()
    assert (seen["status"], [p["code"] for p in seen["problems"]]) == (
        "degraded",
        ["class_above_slot"],
    )
    later = await w.app.state.tool_gateway.call_tool(ctx, session, "search_docs", query)
    assert "24 hours" not in later.content and later.assets_denied == ["regulations"]
    assert ctx.max_data_class_seen is DataClass.INTERNAL
    await w.close()


@pytest.mark.covers("INV-DEP-2", "INV-NS-5")
async def test_disabled_namespace_starts_no_execution(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    assert (await run_in(w.app, session, w.namespaces["alpha"])).execution  # anchor
    r = await w.owner.patch("/namespaces/alpha", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    before = await session.scalar(select(func.count()).select_from(Execution))
    with pytest.raises(GatewayError) as refused:
        await run_in(w.app, session, w.namespaces["alpha"])
    assert (refused.value.code, str(refused.value)) == (
        "namespace_disabled",
        "the Namespace is disabled",
    )
    assert await session.scalar(select(func.count()).select_from(Execution)) == before
    rejected = await audit(session, AuditEventType.EXECUTION_REJECTED)
    assert [(e.namespace_id, e.reason, e.details) for e in rejected] == [
        (w.namespaces["alpha"], "namespace_disabled", {"agent": AGENT})
    ]
    # refused before the PDP: no policy decision after the refusal
    assert not [
        e for e in await audit(session, AuditEventType.POLICY_DENIED)
        if e.occurred_at > rejected[0].occurred_at
    ]  # fmt: skip
    assert (await run_in(w.app, session, w.namespaces["beta"])).execution  # beta still runs
    await w.close()


# ---- the run permissions are the bindings -------------------------------------------------------


@pytest.mark.covers("INV-DEP-1")
async def test_tools_come_from_bound_slots(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path, extra={HELPER: HELPER_MD})
    alice = w.users["alice"]
    memo = await asset(alice, "alpha", "memo", "internal")
    await upload(alice, "alpha", memo["id"], "memo.md", "# Memo\n\nThe office opens at nine.\n")
    staff = await asset(alice, "alpha", "staff", "internal", kind="records")
    r = await alice.post(
        f"/data/assets/{staff['id']}/records", headers=ns("alpha"),
        files={"file": ("staff.csv", STAFF_CSV.encode(), "text/csv")},
    )  # fmt: skip
    assert r.status_code == 201
    d = await create(alice, "alpha", HELPER, {"docs": ["memo"], "model": ["local/default"]})
    await activate(alice, "alpha", d["id"])
    ctx = await run_in(w.app, session, w.namespaces["alpha"], agent=HELPER)
    names = [t["function"]["name"] for t in await w.app.state.tool_gateway.list_tools(ctx)]
    assert names == ["search_docs"]  # records has no table bound: no query_records
    await alice.put(
        f"/deployments/{d['id']}/bindings", headers=ns("alpha"),
        json={"bindings": {"records": ["staff"]}},
    )  # fmt: skip
    ctx = await run_in(w.app, session, w.namespaces["alpha"], agent=HELPER)
    tools = {t["function"]["name"]: t["function"]["parameters"]
             for t in await w.app.state.tool_gateway.list_tools(ctx)}  # fmt: skip
    assert sorted(tools) == ["query_records", "search_docs"]
    assert tools["search_docs"]["properties"]["slot"]["enum"] == ["docs"]
    assert tools["query_records"]["properties"]["slot"]["enum"] == ["records"]
    rows = await w.app.state.tool_gateway.call_tool(
        ctx, session, "query_records", {"name": "Miller"}
    )
    assert "Peter Miller" in rows.content
    # a slot name that is not bound to the tool: refused before the tool, in the audit
    refused = await w.app.state.tool_gateway.call_tool(
        ctx, session, "query_records", {"name": "Miller", "slot": "docs"}
    )
    assert (refused.meta["code"], "Peter" in refused.content) == ("slot_not_bound", False)
    denied = [
        e for e in await audit(session, AuditEventType.POLICY_DENIED)
        if e.execution_id == ctx.execution_id
    ]  # fmt: skip
    assert [(e.tool, e.details["code"]) for e in denied] == [("query_records", "slot_not_bound")]
    await w.close()


@pytest.mark.covers("INV-DEP-1", "INV-CLS-1")
async def test_source_outside_the_binding_is_not_searched(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    memo = await asset(alice, "alpha", "memo", "internal")
    await upload(
        alice, "alpha", memo["id"], "memo.md", "# Memo\n\nThe contract penalty is waived.\n"
    )
    await w.app.state.indexer.wait_all()
    ctx = await run_in(w.app, session, w.namespaces["alpha"])
    result = await w.app.state.tool_gateway.call_tool(
        ctx, session, "search_docs", {"query": "contract penalty"}
    )
    assert "penalty 7 percent" in result.content  # anchor: the bound source answers
    assert "waived" not in result.content
    assert (result.assets_allowed, result.assets_denied) == (["contracts"], [])
    await w.close()


async def test_read_doc_opens_a_cited_document_of_its_slot_only(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    memo = await asset(alice, "alpha", "memo", "internal")
    other = await upload(alice, "alpha", memo["id"], "memo.md", "# Memo\n\nUnbound memo text.\n")
    await w.app.state.indexer.wait_all()
    ctx = await run_in(w.app, session, w.namespaces["alpha"])
    tools = w.app.state.tool_gateway
    found = await tools.call_tool(ctx, session, "search_docs", {"query": "contract penalty"})
    ref = found.citations[0].document_id
    assert ref == w.docs["alpha/contracts"]["id"]
    opened = await tools.call_tool(ctx, session, "read_doc", {"ref": ref})
    assert "penalty 7 percent" in opened.content and opened.data_class is DataClass.CONFIDENTIAL
    assert ctx.max_data_class_seen is DataClass.CONFIDENTIAL
    outside = await tools.call_tool(ctx, session, "read_doc", {"ref": other.json()["id"]})
    assert (outside.content, outside.is_error, outside.citations) == (
        "Document not found.",
        True,
        [],
    )
    reasons = [
        (e.tool, e.reason) for e in await audit(session, AuditEventType.POLICY_DENIED)
        if e.execution_id == ctx.execution_id
    ]  # fmt: skip
    assert reasons == [("read_doc", "source_not_in_slot")]
    await w.close()


@pytest.mark.covers("INV-DEP-1")
async def test_unregistered_tool_of_a_slot_is_not_offered(make_app, session, tmp_path, backends):
    """Document Assistant has a slot of kind agent; a core without ask_agent offers no such tool
    and says so in the span of the Execution."""
    from tests.fixtures.world import seed_chat
    from yorath.control.journal import SpanKind, TraceSpan
    from yorath.enforcement.gateway.tools import ToolGateway
    from yorath.runtime.tools.registry import ToolRegistry

    api, app = await seed_chat(session, make_app, tmp_path)
    registry = ToolRegistry()  # a core whose registry has search_docs only
    registry.register("search_docs", app.state.tools.get("search_docs"))
    app.state.tool_gateway = ToolGateway(
        registry, app.state.pdp, app.state.journal,
        sessions=app.state.sessions, secrets=app.state.secrets,
    )  # fmt: skip
    conv = (await api.post("/chat/conversations", json={})).json()
    events = await ask(api, conv["id"], "How many vacation days can I carry over?")
    done = event(events, "done")
    root = await session.scalar(
        select(TraceSpan).where(
            TraceSpan.execution_id == uuid.UUID(done["execution_id"]),
            TraceSpan.kind == SpanKind.EXECUTION,
        )
    )
    assert sorted(root.attributes["yorath.tools.unavailable"]) == ["ask_agent", "read_doc"]
    llm = await session.scalar(
        select(TraceSpan)
        .where(
            TraceSpan.execution_id == uuid.UUID(done["execution_id"]),
            TraceSpan.kind == SpanKind.LLM,
        )
        .order_by(TraceSpan.started_at)
        .limit(1)
    )
    assert llm.attributes["yorath.tools"] == ["search_docs"]
    await api.aclose()


# ---- built-in Deployments of default ----------------------------------------------------------


@pytest.mark.covers("INV-DEP-6")
async def test_fresh_install_activates_builtin_deployments_and_keeps_a_changed_one(
    make_app, session, tmp_path
):
    api = await external_chat(session, make_app, tmp_path)
    assert (await api.post("/data/demo-hr")).status_code == 201
    agents = {a["name"]: a for a in (await api.get("/agents")).json()}
    da = agents["document-assistant"]["deployment"]
    assert (da["namespace"], da["status"], da["customized"]) == ("default", "active", False)
    assert da["bindings"] == {
        "docs": ["team-docs"], "records": ["hr-vacations"],
        "model": ["local/default", "openrouter/default"], "research": ["research-agent"],
    }  # fmt: skip
    assert agents["model-api"]["deployment"]["bindings"] == {"model": ["local/default", "local/*"]}

    r = await api.put(
        f"/deployments/{da['id']}/bindings", json={"bindings": {"model": ["local/default"]}}
    )
    assert r.status_code == 200 and r.json()["customized"] is True
    await sync_agents_dir(session, AGENTS_DIR)
    after = next(
        a["deployment"] for a in (await api.get("/agents")).json()
        if a["name"] == "document-assistant"
    )  # fmt: skip
    assert after["bindings"]["model"] == ["local/default"]
    await api.aclose()


async def test_deploy_cli_creates_checks_and_activates(make_app, session, tmp_path, database_url):
    w = await build(session, make_app, tmp_path)
    await grant_model(w.owner, session, "shared")
    env = {**os.environ, "YORATH_DATABASE_URL": database_url,
           "YORATH_AGENTS_DIR": str(w.app.state.settings.agents_dir)}  # fmt: skip

    def cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "yorath.cli", "deploy", *args],
            cwd=CORE, capture_output=True, text=True, env=env,
        )  # fmt: skip

    made = cli("create", AGENT, "-n", "shared", "--bind", "model=local/default")
    assert made.returncode == 0, made.stderr
    assert made.stdout.splitlines()[0] == (
        f"shared/{AGENT}: draft, revision 1 (latest), model → local/default"
    )
    check = cli("check", AGENT, "-n", "shared")
    assert (check.returncode, check.stdout) == (
        1, "slot docs: slot_unbound: slot docs is not bound\ncheck: 1 problem(s)\n"
    )  # fmt: skip
    refused = cli("activate", AGENT, "-n", "shared")
    assert refused.returncode == 1 and "check_failed" in refused.stderr
    bound = cli("bind", AGENT, "-n", "shared", "--bind", "docs=shared/regulations")
    assert bound.returncode == 0, bound.stderr
    done = cli("activate", AGENT, "-n", "shared")
    assert done.stdout.strip() == (
        f"shared/{AGENT}: active, revision 1 (latest), docs → regulations; model → local/default"
    )
    listed = cli("list", "-n", "shared")
    assert listed.stdout.strip() == done.stdout.strip()
    off = cli("disable", AGENT, "-n", "shared")
    assert off.stdout.startswith(f"shared/{AGENT}: disabled")
    await w.close()


async def test_custom_file_of_the_removed_format_is_migrated(make_app, session, tmp_path):
    """The update step: an agents/custom file with tools/data/model becomes slots, keeps a copy, and
    gets a Deployment in default bound to the same source and model."""
    import shutil

    from tests.fixtures.world import seed_chat
    from yorath.control.agents.migrate import migrate_custom_agents
    from yorath.control.model import RuntimeType

    agents = tmp_path / "agents"
    shutil.copytree(AGENTS_DIR, agents)
    api, app = await seed_chat(session, make_app, tmp_path, agents_dir=agents)
    old = (
        "---\nname: faq-old\ndescription: FAQ\nruntime: native\nmodel: local/default\n"
        "mode: delegated\ntools: [search_docs]\ndata: [team-docs]\nmax_data_class: internal\n"
        "triggers: [chat]\n---\nAnswer from the FAQ.\n"
    )
    (agents / "custom").mkdir()
    (agents / "custom" / "faq-old.md").write_text(old, encoding="utf-8")
    # the database of the previous version knows the agent with its old header
    native = await session.scalar(select(RuntimeType.id).where(RuntimeType.name == "native"))
    agent = Agent(name="faq-old", display_name="faq-old", hosting="managed", mode="delegated",
                  runtime_type_id=native)  # fmt: skip
    session.add(agent)
    await session.flush()
    session.add(AgentRevision(agent_id=agent.id, revision_no=1, path="custom/faq-old.md",
                              content_sha256="0" * 64, front_matter={"name": "faq-old", "data": ["team-docs"]}))  # fmt: skip
    await session.commit()

    lines = await migrate_custom_agents(session, agents, "0.8.0")
    assert lines == ["faq-old: migrated to slots, previous file kept as faq-old.md.bak-0.8.0"]
    assert (agents / "custom" / "faq-old.md.bak-0.8.0").read_text(encoding="utf-8") == old
    text = (agents / "custom" / "faq-old.md").read_text(encoding="utf-8")
    assert "team-docs" not in text and "requires:" in text and "Answer from the FAQ." in text
    listed = next(a for a in (await api.get("/agents")).json() if a["name"] == "faq-old")
    assert listed["revision"]["revision_no"] == 2
    assert listed["revision"]["card"]["requires"]["docs"] == {
        "kind": "data", "operations": ["search"], "max_class": "internal", "optional": False
    }  # fmt: skip
    assert (listed["deployment"]["status"], listed["deployment"]["bindings"]) == (
        "active", {"docs": ["team-docs"], "model": ["local/default"]}
    )  # fmt: skip
    migrated = await audit(session, AuditEventType.AGENT_MIGRATED)
    assert [(e.details["agent"], e.details["backup"], e.details["revision"]) for e in migrated] == [
        ("faq-old", "faq-old.md.bak-0.8.0", 2)
    ]
    # the old revision stays for history, nothing runs on it
    old_rev = await session.scalar(
        select(AgentRevision).where(
            AgentRevision.revision_no == 1, AgentRevision.agent_id == agent.id
        )
    )
    assert old_rev is not None
    assert await migrate_custom_agents(session, agents, "0.8.0") == []  # once only
    conv = (await api.post("/chat/conversations", json={"agent": "faq-old"})).json()
    assert conv["agent_id"] == str(agent.id)
    await api.aclose()


@pytest.mark.covers("INV-DEP-4", "INV-NS-5")
async def test_admin_sees_the_agents_of_its_namespace_and_chat_runs_on_its_deployment(
    make_app, session, tmp_path, backends
):
    w = await build(session, make_app, tmp_path, extra={HELPER: HELPER_MD})
    alice = w.users["alice"]
    listed = (await alice.get("/agents", headers=ns("alpha"))).json()
    assert [(a["name"], a["deployment"]["namespace"]) for a in listed] == [(AGENT, "alpha")]
    owner_view = {a["name"] for a in (await w.owner.get("/agents", headers=ns("alpha"))).json()}
    assert owner_view == {AGENT, HELPER}  # the owner sees every registered agent
    assert (await w.users["eve"].get("/agents", headers=ns("alpha"))).status_code == 403
    conv = await alice.post("/chat/conversations", headers=ns("alpha"), json={"agent": AGENT})
    assert conv.status_code == 201, conv.text
    events = await ask_in(alice, "alpha", conv.json()["id"], "contract penalty")
    done = event(events, "done")
    execution = await session.get(Execution, uuid.UUID(done["execution_id"]))
    assert (execution.deployment_id, execution.namespace_id) == (
        uuid.UUID(w.deployments["alpha"]), w.namespaces["alpha"]
    )  # fmt: skip
    await w.close()


async def ask_in(api: AsyncClient, space: str, conversation_id: str, text: str) -> list:
    async with api.stream(
        "POST", f"/chat/conversations/{conversation_id}/messages", headers=ns(space),
        json={"content": text},
    ) as r:  # fmt: skip
        assert r.status_code == 200
        return await read_sse(r)
