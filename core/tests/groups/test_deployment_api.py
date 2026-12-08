"""Operations API by a Deployment key (decision 50, criterion 17) on a live database, with the Zammad
connector of the distribution in front of a fake Zammad: one revision of ``contract-support`` in
``alpha`` and ``beta``, each with its contracts, queue, model and key.

Two HTTP clients play the workflow: the Python client of the docs (httpx) and the Dify DSL of the
docs run node by node with raw ASGI requests (``tests.fixtures.dify``)."""

import asyncio
import importlib.util
import json
import secrets
import uuid

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select, text, update

from tests.fixtures.catalog import audit_of
from tests.fixtures.deployment_api import (
    ANSWER,
    EXAMPLES,
    MODEL,
    QUESTION,
    TICKET,
    build_api_world,
    issue_key,
)
from tests.fixtures.dify import DifyRun, asgi_request, http_nodes, load
from tests.fixtures.namespaces import ns, upload
from tests.fixtures.world import register_model
from yorath.control.journal import AuditEvent, AuditEventType, SpanKind, TraceSpan
from yorath.control.model import (
    DataClass,
    Deployment,
    DeploymentKey,
    Execution,
    ExecutionStatus,
    ExecutionTrigger,
    IdempotencyRecord,
    ModelProvider,
    ModelResource,
    Namespace,
    ServiceAccount,
)
from yorath.enforcement import gateway
from yorath.enforcement.gateway.runs import IDLE_LOCK, close_idle

pytestmark = pytest.mark.group
SEARCH = "/api/v1/slots/contracts/search"
READ = "/api/v1/slots/contracts/read"
THREAD = "/api/v1/slots/conversation/read_thread"
NOTE = "/api/v1/slots/conversation/create_internal_note"
DSL = load(EXAMPLES / "contract-support.dify.yml")


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    """The connector listens on 127.0.0.1: a developer's proxy settings must not catch it."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)


@pytest.fixture
async def w(make_app, session, tmp_path, backends):
    world = await build_api_world(session, make_app, tmp_path, backends)
    yield world
    await world.close()
    assert world.zammad.unexpected == []


def api_routes(routes, prefix: str = "") -> list[tuple[str, APIRoute]]:
    """(full path, route) of every API route of the application, through the routers it
    includes."""
    out: list[tuple[str, APIRoute]] = []
    for route in routes:
        if isinstance(route, APIRoute):
            out.append((prefix + route.path, route))
        elif hasattr(route, "original_router"):
            out += api_routes(route.original_router.routes, prefix + route.include_context.prefix)
    return out


def python_client():
    spec = importlib.util.spec_from_file_location(
        "contract_support_client", EXAMPLES / "contract_support_client.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dify(w, space: str) -> DifyRun:
    return DifyRun(
        w.app, DSL, {"YORATH_URL": "https://yorath.example", "YORATH_KEY": w.keys[space]}
    )


async def raw(w, key: str, method: str, path: str, body=None, **headers):
    """The same call as the Python client, with the raw ASGI client of the Dify runner."""
    data = json.dumps(body).encode() if body is not None else b""
    hdrs = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", **headers}
    return await asgi_request(w.app, method, path, hdrs, data)


def same(answer: dict) -> dict:
    """What two clients must get alike: everything except the id of their own Execution."""
    return {k: v for k, v in answer.items() if k not in ("execution_id",)}


async def events(session, kind: AuditEventType, namespace_id=None) -> list[AuditEvent]:
    found = await audit_of(session, kind)
    return [e for e in found if namespace_id is None or e.namespace_id == namespace_id]


async def externals(session, deployment_id: str) -> list[Execution]:
    return list(
        (
            await session.scalars(
                select(Execution)
                .where(Execution.deployment_id == uuid.UUID(deployment_id))
                .order_by(Execution.created_at)
                .execution_options(populate_existing=True)
            )
        ).all()
    )


# ---- the key ---------------------------------------------------------------------------------


async def test_key_is_shown_once_and_listed_by_prefix(w, session):
    alpha = w.ns.namespaces["alpha"]
    listed = (
        await w.admin("alpha").get(
            f"/deployments/{w.deployments['alpha']}/keys", headers=ns("alpha")
        )
    ).json()
    assert len(listed) == 1
    row = listed[0]
    assert "key" not in row and row["prefix"] == w.keys["alpha"][:12]
    assert (row["expires_at"], row["revoked_at"], row["live"]) == (None, None, True)
    assert w.keys["alpha"].startswith("yrd_") and len(w.keys["alpha"]) == 47
    stored = await session.scalar(
        select(DeploymentKey).where(DeploymentKey.id == uuid.UUID(row["id"]))
    )
    assert w.keys["alpha"] not in (stored.key_hash, stored.prefix) and len(stored.key_hash) == 64
    created = await events(session, AuditEventType.DEPLOYMENT_KEY_CREATED, alpha)
    assert [e.details["prefix"] for e in created] == [w.keys["alpha"][:12]]
    assert w.keys["alpha"] not in json.dumps([e.details for e in created])
    # a call writes the time and the address of its source
    r = await w.workflow("alpha").get("/api/v1/slots")
    assert r.status_code == 200
    after = (
        await w.admin("alpha").get(
            f"/deployments/{w.deployments['alpha']}/keys", headers=ns("alpha")
        )
    ).json()[0]
    assert after["last_used_at"] is not None and after["last_used_from"] == "127.0.0.1"


async def test_rotation_without_a_pause_and_revoke_acts_on_the_next_call(w):
    admin, d = w.admin("alpha"), w.deployments["alpha"]
    first = w.workflow("alpha")
    second_key = await issue_key(admin, "alpha", d)
    second = w.caller(second_key["key"])
    body = {"query": QUESTION}
    assert (await first.post(SEARCH, json=body)).status_code == 200
    assert (await second.post(SEARCH, json=body)).status_code == 200
    r = await admin.delete(f"/deployments/{d}/keys/{w.key_ids['alpha']}", headers=ns("alpha"))
    assert r.status_code == 204
    refused = await first.post(SEARCH, json=body)
    assert (refused.status_code, refused.json()["code"]) == (401, "invalid_deployment_key")
    assert refused.headers["content-type"] == "application/problem+json"
    assert (await second.post(SEARCH, json=body)).status_code == 200


async def test_third_live_key_is_refused(w):
    admin, d = w.admin("alpha"), w.deployments["alpha"]
    await issue_key(admin, "alpha", d)
    r = await admin.post(f"/deployments/{d}/keys", headers=ns("alpha"), json={})
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "too_many_keys")
    keys = (await admin.get(f"/deployments/{d}/keys", headers=ns("alpha"))).json()
    assert len(keys) == 2


async def test_expired_key_and_inactive_deployment_stop_the_next_call(w, session):
    admin, d = w.admin("alpha"), w.deployments["alpha"]
    body = {"query": QUESTION}
    assert (await w.workflow("alpha").post(SEARCH, json=body)).status_code == 200
    await session.execute(
        update(DeploymentKey).where(DeploymentKey.id == uuid.UUID(w.key_ids["alpha"]))
        .values(expires_at=text("now() - interval '1 second'"))
    )  # fmt: skip
    await session.commit()
    r = await w.workflow("alpha").post(SEARCH, json=body)
    assert (r.status_code, r.json()["code"]) == (401, "invalid_deployment_key")
    fresh = w.caller((await issue_key(admin, "alpha", d))["key"])
    assert (await fresh.post(SEARCH, json=body)).status_code == 200
    assert (await admin.post(f"/deployments/{d}/disable", headers=ns("alpha"))).status_code == 200
    r = await fresh.post(SEARCH, json=body)
    assert (r.status_code, r.json()["code"]) == (403, "agent_disabled")


async def test_key_is_only_for_an_external_runtime(w):
    native = w.ns.deployments["alpha"]  # the ns-reader agent runs on the Yorath loop
    r = await w.admin("alpha").post(f"/deployments/{native}/keys", headers=ns("alpha"), json={})
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "not_an_external_runtime")


# ---- the key decides the scope ---------------------------------------------------------------


@pytest.mark.covers("INV-DAPI-1")
async def test_namespace_chosen_by_a_parameter_is_refused_and_audited(w, session):
    beta = w.workflow("beta")
    before = len(await externals(session, w.deployments["beta"]))
    for call in (
        beta.post(SEARCH + "?namespace=alpha", json={"query": QUESTION}),
        beta.post(SEARCH, json={"query": QUESTION, "namespace": "alpha"}),
        beta.post(NOTE, json={"ticket_id": 1, "body": "x", "connection": w.connections["alpha"]["id"]},
                  headers={"Idempotency-Key": "k-scope"}),
        beta.post(SEARCH, json={"query": QUESTION}, headers={"X-Yorath-Namespace": "alpha"}),
    ):  # fmt: skip
        r = await call
        assert (r.status_code, r.json()["code"]) == (422, "unexpected_scope")
    audited = await events(session, AuditEventType.REQUEST_UNEXPECTED_SCOPE)
    assert [(e.namespace_id, e.details["fields"]) for e in audited] == [
        (w.ns.namespaces["beta"], ["namespace"]),
        (w.ns.namespaces["beta"], ["namespace"]),
        (w.ns.namespaces["beta"], ["connection"]),
        (w.ns.namespaces["beta"], ["x-yorath-namespace"]),
    ]
    # nothing ran: no Execution, no call to Zammad
    assert len(await externals(session, w.deployments["beta"])) == before
    assert w.zammad.requests == []
    # anchor: the same call without the scope field is served from beta's own contracts
    ok = (await beta.post(SEARCH, json={"query": QUESTION})).json()
    assert ok["result"]["citations"][0]["filename"] == "beta-sla.md"
    assert {c["filename"] for c in ok["result"]["citations"]} <= {"beta-sla.md", "beta-contract.md"}


GW = "X-Yorath-Gateway-Key"


async def gateway_on(w, space: str) -> str:
    """Turns the gateway of the Namespace on; its gateway key."""
    r = await w.admin(space).put("/egress/mode", headers=ns(space), json={"mode": "enforce"})
    assert r.status_code == 200, r.text
    return await w.app.state.secrets.get(f"egress/gateway-key/{w.ns.namespaces[space]}")


@pytest.mark.covers("INV-DAPI-1")
async def test_key_of_a_namespace_with_a_gateway_works_only_through_that_gateway(w, session):
    """A Deployment key that leaked out of the network of its Namespace opens nothing: not
    directly, not with a forged header, not through the gateway of another Namespace."""
    beta = w.workflow("beta")
    body = {"query": QUESTION}
    assert (await beta.post(SEARCH, json=body)).status_code == 200  # the gateway is off: directly
    before = len(await externals(session, w.deployments["beta"]))
    keys = {space: await gateway_on(w, space) for space in ("alpha", "beta")}
    chat = {"model": MODEL["beta"][0], "messages": [{"role": "user", "content": QUESTION}]}
    for call in (
        beta.post(SEARCH, json=body),
        beta.post(SEARCH, json=body, headers={GW: "beta"}),  # a name is not a proof
        beta.post(SEARCH, json=body, headers={GW: "ygw_" + "x" * 43}),
        beta.get("/api/v1/slots"),
        beta.get("/v1/models"),
        beta.post("/v1/chat/completions", json=chat),
    ):
        r = await call
        assert (r.status_code, r.json().get("code")) == (403, "gateway_required"), r.text
    for call in (
        beta.post(SEARCH, json=body, headers={GW: keys["alpha"]}),
        beta.post("/v1/chat/completions", json=chat, headers={GW: keys["alpha"]}),
    ):
        r = await call
        assert (r.status_code, r.json().get("code")) == (403, "key_of_another_namespace"), r.text
    audited = await events(session, AuditEventType.EGRESS_BLOCKED)
    alpha_id, beta_id = w.ns.namespaces["alpha"], w.ns.namespaces["beta"]
    assert [(e.namespace_id, e.details["reason"], e.details["path"]) for e in audited] == [
        (beta_id, "gateway_required", SEARCH),
        (beta_id, "gateway_required", SEARCH),
        (beta_id, "gateway_required", SEARCH),
        (beta_id, "gateway_required", "/api/v1/slots"),
        (beta_id, "gateway_required", "/v1/models"),
        (beta_id, "gateway_required", "/v1/chat/completions"),
        (alpha_id, "key_of_another_namespace", SEARCH),
        (beta_id, "key_of_another_namespace", SEARCH),
        (alpha_id, "key_of_another_namespace", "/v1/chat/completions"),
        (beta_id, "key_of_another_namespace", "/v1/chat/completions"),
    ]
    # the journal of the key's Namespace names the key by its prefix; the other one does not
    prefix = w.keys["beta"][:12] + "…"
    assert [e.details.get("deployment_key") for e in audited[-2:]] == [None, prefix]
    assert audited[0].details["deployment_key"] == prefix
    written = json.dumps([e.details for e in audited])
    assert w.keys["beta"] not in written
    assert keys["alpha"] not in written and keys["beta"] not in written
    # nothing ran: no Execution, no model call
    assert len(await externals(session, w.deployments["beta"])) == before
    # anchor: through the gateway of its own Namespace the same key is served
    ok = (await beta.post(SEARCH, json=body, headers={GW: keys["beta"]})).json()
    assert ok["result"]["citations"][0]["filename"] == "beta-sla.md"
    # the gateway off again: the key works directly
    r = await w.admin("beta").put("/egress/mode", headers=ns("beta"), json={"mode": "off"})
    assert r.status_code == 200
    assert (await beta.post(SEARCH, json=body)).status_code == 200


@pytest.mark.covers("INV-DAPI-1")
async def test_document_of_another_namespace_is_not_found_like_a_random_id(w, session):
    alpha_doc = w.sla["alpha"]["id"]
    beta_doc = w.sla["beta"]["id"]
    beta = w.workflow("beta")
    own = await beta.post(READ, json={"ref": beta_doc})
    assert own.status_code == 200 and "four hours" in own.json()["result"]["content"]
    foreign = await beta.post(READ, json={"ref": alpha_doc})
    random = await beta.post(READ, json={"ref": str(uuid.uuid4())})
    assert (foreign.status_code, foreign.json()["code"]) == (404, "not_found")
    assert same(foreign.json()) == same(random.json())
    assert "one hour" not in foreign.text and "alpha-sla" not in foreign.text
    # the reason is in the audit of beta, for its admin
    denied = await events(session, AuditEventType.NAMESPACE_DENIED, w.ns.namespaces["beta"])
    assert [(e.reason, e.details.get("resource_id")) for e in denied][-1][0] == "foreign_namespace"
    r = await w.admin("beta").get(
        "/journal/events", headers=ns("beta"), params={"decision": "deny"}
    )
    assert "foreign_namespace" in [e["reason"] for e in r.json()]


async def test_foreign_correlation_id_starts_a_run_of_its_own(w, session):
    alpha, beta = w.workflow("alpha"), w.workflow("beta")
    assert (
        await alpha.post(SEARCH, json={"query": QUESTION}, headers={"X-Yorath-Run": "r-shared"})
    ).status_code == 200
    a_run = (await externals(session, w.deployments["alpha"]))[-1]
    assert (
        await beta.post(SEARCH, json={"query": QUESTION}, headers={"X-Yorath-Run": "r-shared"})
    ).status_code == 200
    b_run = (await externals(session, w.deployments["beta"]))[-1]
    assert a_run.id != b_run.id
    assert (b_run.namespace_id, b_run.correlation_id) == (w.ns.namespaces["beta"], "r-shared")
    again = (await externals(session, w.deployments["alpha"]))[-1]
    assert (again.id, again.namespace_id, again.last_activity_at) == (
        a_run.id, w.ns.namespaces["alpha"], a_run.last_activity_at,
    )  # fmt: skip


async def test_key_opens_nothing_but_the_operations_and_the_model(w):
    """Every route of the application: a live Deployment key gets exactly what a forged key of the
    same shape gets, except the operations API and the two model routes."""
    allowed = {("GET", "/api/v1/slots"), ("POST", "/api/v1/slots/{slot}/{operation}"),
               ("GET", "/v1/models"), ("POST", "/v1/chat/completions")}  # fmt: skip
    forged = "yrd_" + secrets.token_hex(21)[:43]
    routes = [(method, full, route) for full, route in api_routes(w.app.routes)
              for method in sorted(route.methods)]  # fmt: skip
    assert len(routes) > 100  # anchor: the whole application, not two examples
    opened = []
    for method, full, route in routes:
        path = full
        for name, conv in route.param_convertors.items():
            value = {"slot": "contracts", "operation": "search"}.get(name)
            if value is None:
                value = str(uuid.uuid4()) if name.endswith("_id") or name == "id" else "x"
                if conv.__class__.__name__ == "IntegerConvertor":
                    value = "1"
            path = path.replace("{" + name + "}", value).replace("{" + name + ":path}", value)
        body = {"query": QUESTION} if (method, full) in allowed and method == "POST" else {}
        if full == "/v1/chat/completions":
            body = {"messages": [{"role": "user", "content": "hi"}]}
        real = await raw(w, w.keys["alpha"], method, path, body)
        fake = await raw(w, forged, method, path, body)
        if (method, full) in allowed:
            assert (real.status, fake.status) == (200, 401), (method, path)
        elif real.status != fake.status:
            opened.append((method, full, real.status, fake.status))
    assert opened == []


async def test_key_does_not_open_the_panel_or_the_journal(w):
    for path in ("/agents", "/journal/events", "/deployments", "/data/assets"):
        r = await w.workflow("alpha").get(path)
        assert (r.status_code, r.json()["detail"]) == (401, "not_authenticated"), path
    # anchor: the admin gets them
    assert (await w.admin("alpha").get("/agents", headers=ns("alpha"))).status_code == 200


# ---- the operations API ----------------------------------------------------------------------


async def test_slots_describe_the_operations_and_schemas(w):
    r = await w.workflow("alpha").get("/api/v1/slots")
    body = r.json()
    assert (body["agent"], body["runtime"], body["data_class"]) == (
        "contract-support", "dify", "confidential",
    )  # fmt: skip
    slots = {s["name"]: s for s in body["slots"]}
    assert [(o["name"], o["url"], o["effect"], o["idempotency_key"])
            for o in slots["contracts"]["operations"]] == [
        ("search", SEARCH, "read", "not_used"), ("read", READ, "read", "not_used"),
    ]  # fmt: skip
    assert [(o["name"], o["effect"], o["idempotency_key"]) for o in slots["conversation"]["operations"]] == [
        ("read_thread", "read", "not_used"), ("create_internal_note", "write", "required"),
    ]  # fmt: skip
    note = slots["conversation"]["operations"][1]["input_schema"]
    assert note["required"] == ["ticket_id", "body"] and "slot" not in note["properties"]
    assert (slots["model"]["models"], slots["model"]["endpoint"]) == (
        ["local/alpha-chat"], "/v1/chat/completions",
    )  # fmt: skip


async def test_search_from_dify_returns_own_contracts_only(w, session):
    run = await dify(w, "alpha").run({"ticket_id": TICKET["alpha"]}, until="search")
    found = run.answers["search"].json()
    assert run.answers["search"].status == 200
    cites = found["result"]["citations"]
    assert {c["asset"] for c in cites} == {"contracts"}
    assert (
        cites[0]["filename"] == "alpha-sla.md" and cites[0]["document_id"] == w.sla["alpha"]["id"]
    )
    assert "one hour" in found["result"]["content"]
    assert (
        "four hours" not in found["result"]["content"] and "beta" not in found["result"]["content"]
    )
    assert found["data_class"] == "confidential"
    run_ex = await session.get(Execution, uuid.UUID(found["execution_id"]))
    assert (run_ex.trigger, run_ex.correlation_id) == (ExecutionTrigger.EXTERNAL, run.run_id)


async def test_python_and_dify_get_the_same_answers_and_refusals(w):
    py = w.workflow("alpha")
    body = {"query": QUESTION}
    a = await py.post(SEARCH, json=body)
    b = await raw(w, w.keys["alpha"], "POST", SEARCH, body)
    assert (a.status_code, same(a.json())) == (b.status, same(b.json()))
    assert a.json()["result"]["citations"][0]["filename"] == "alpha-sla.md"
    # the refusal for beta's key and alpha's document is the same for both
    ref = {"ref": w.sla["alpha"]["id"]}
    c = await w.workflow("beta").post(READ, json=ref)
    d = await raw(w, w.keys["beta"], "POST", READ, ref)
    assert (c.status_code, same(c.json())) == (d.status, same(d.json()))
    assert (d.status, d.json()["code"], d.headers["content-type"]) == (
        404, "not_found", "application/problem+json",
    )  # fmt: skip


async def test_slot_that_is_not_bound_is_refused_and_audited(w, session):
    r = await w.workflow("alpha").post("/api/v1/slots/hr/query", json={"question": "x"})
    assert (r.status_code, r.json()["code"]) == (403, "slot_not_bound")
    denied = await events(session, AuditEventType.POLICY_DENIED, w.ns.namespaces["alpha"])
    assert [(e.details["code"], e.execution_id is not None) for e in denied][-1] == (
        "slot_not_bound", True,
    )  # fmt: skip
    assert r.json()["execution_id"] == str(denied[-1].execution_id)


async def test_arguments_outside_the_schema_are_refused(w):
    alpha = w.workflow("alpha")
    r = await alpha.post(SEARCH, json={"query": QUESTION, "limit": 3})
    assert (r.status_code, r.json()["code"], r.json()["detail"]) == (
        422, "invalid_arguments", "unknown argument limit",
    )  # fmt: skip
    r = await alpha.post(THREAD, json={"ticket_id": "one"})
    assert (r.status_code, r.json()["code"]) == (422, "invalid_arguments")
    assert w.zammad.requests == []


# ---- the model -------------------------------------------------------------------------------


async def test_each_namespace_gets_its_own_model(w, session, backends):
    for space in ("alpha", "beta"):
        r = await w.workflow(space).post(
            "/v1/chat/completions", json={"messages": [{"role": "user", "content": QUESTION}]}
        )
        assert r.status_code == 200, r.text
        assert r.json()["choices"][0]["message"]["content"] == ANSWER[space]
        assert backends.chat[-1]["model"] == MODEL[space][1]
    called = await events(session, AuditEventType.LLM_CALLED)
    assert [(e.namespace_id, e.model) for e in called] == [
        (w.ns.namespaces["alpha"], "fake-alpha"), (w.ns.namespaces["beta"], "fake-beta"),
    ]  # fmt: skip
    listed = (await w.workflow("beta").get("/v1/models")).json()
    assert [m["id"] for m in listed["data"]] == ["local/beta-chat"]
    other = await w.workflow("beta").post(
        "/v1/chat/completions",
        json={"model": "local/alpha-chat", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert (other.status_code, other.json()["error"]["code"]) == (403, "model_not_allowed")


@pytest.mark.covers("INV-DAPI-2")
async def test_model_that_may_not_receive_the_contract_is_blocked(w, session, backends):
    await register_model(
        session,
        "local/narrow",
        ModelProvider.OLLAMA,
        "fake-narrow",
        [DataClass.PUBLIC, DataClass.INTERNAL],
    )
    from tests.fixtures.deployment_api import grant

    await grant(w.ns.owner, session, "local/narrow", "alpha")
    admin, d = w.admin("alpha"), w.deployments["alpha"]
    r = await admin.put(
        f"/deployments/{d}/bindings",
        headers=ns("alpha"),
        json={"bindings": {"model": ["local/narrow"]}},
    )
    assert r.json()["status"] == "degraded"
    r = await admin.post(f"/deployments/{d}/activate", headers=ns("alpha"))
    assert r.status_code == 422
    assert [(p["slot"], p["code"]) for p in r.json()["detail"]["problems"]] == [
        ("model", "model_class_too_low")
    ]
    # back to the model of the binding; then the model is narrowed after activation
    await admin.put(
        f"/deployments/{d}/bindings",
        headers=ns("alpha"),
        json={"bindings": {"model": ["local/alpha-chat"]}},
    )
    await session.execute(
        update(ModelResource).where(ModelResource.name == "local/alpha-chat")
        .values(allowed_data_classes=["public", "internal"])
    )  # fmt: skip
    await session.commit()
    calls = len(backends.chat)
    r = await w.workflow("alpha").post(
        "/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]}
    )
    assert (r.status_code, r.json()["error"]["code"]) == (403, "model_denied")
    assert len(backends.chat) == calls  # never reached the provider
    denied = await events(session, AuditEventType.POLICY_DENIED, w.ns.namespaces["alpha"])
    assert (denied[-1].model, denied[-1].data_class) == ("fake-alpha", DataClass.CONFIDENTIAL)


# ---- the class ceiling of the external runtime -----------------------------------------------


async def test_source_above_the_runtime_ceiling_does_not_activate(w):
    admin, d = w.admin("alpha"), w.deployments["alpha"]
    r = await admin.put(
        f"/deployments/{d}/external-class", headers=ns("alpha"), json={"data_class": "internal"}
    )
    assert r.json()["status"] == "degraded"
    assert r.json()["external"]["data_class"] == "internal"
    r = await admin.post(f"/deployments/{d}/activate", headers=ns("alpha"))
    assert [(p["slot"], p["code"]) for p in r.json()["detail"]["problems"]] == [
        ("contracts", "runtime_class_too_low"), ("conversation", "runtime_class_too_low"),
    ]  # fmt: skip
    # the admin cannot go above the owner's ceiling of the runtime
    r = await admin.put(
        f"/deployments/{d}/external-class", headers=ns("alpha"), json={"data_class": "restricted"}
    )
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "above_runtime_ceiling")
    # and the owner lowering the runtime ceiling degrades the Deployment the same way
    beta = w.deployments["beta"]
    r = await w.ns.owner.put("/runtime-types/dify", json={"max_data_class": "internal"})
    assert r.json()["max_data_class"] == "internal"
    view = (await w.admin("beta").get(f"/deployments/{beta}", headers=ns("beta"))).json()
    assert view["status"] == "degraded"
    assert {p["code"] for p in view["problems"]} == {"runtime_class_too_low"}
    r = await w.workflow("beta").post(SEARCH, json={"query": QUESTION})
    assert (r.status_code, r.json()["code"]) == (403, "deployment_not_active")


@pytest.mark.covers("INV-DAPI-2")
async def test_document_above_the_ceiling_in_an_allowed_source_is_withheld(w, session):
    admin, d = w.admin("alpha"), w.deployments["alpha"]
    made = await admin.post(
        "/data/assets", headers=ns("alpha"),
        json={"name": "faq", "data_class": "internal", "access_rules": {"roles": ["owner", "member"], "departments": []}},
    )  # fmt: skip
    asset = made.json()["id"]
    assert (
        await upload(
            admin,
            "alpha",
            asset,
            "faq.md",
            "# FAQ\n\nThe response time for a support request is listed in the contract.\n",
        )
    ).status_code == 201
    secret = await admin.post(
        f"/data/assets/{asset}/documents", headers=ns("alpha"), data={"data_class": "confidential"},
        files={"file": ("vip.md", b"# VIP\n\nThe response time for a support request of VIP is ten minutes.\n", "text/markdown")},
    )  # fmt: skip
    assert secret.status_code == 201, secret.text
    await w.app.state.indexer.wait_all()
    conn = w.connections["alpha"]["id"]
    await admin.patch(f"/connections/{conn}", headers=ns("alpha"), json={"data_class": "internal"})
    await admin.put(
        f"/deployments/{d}/bindings", headers=ns("alpha"), json={"bindings": {"contracts": ["faq"]}}
    )
    await admin.put(
        f"/deployments/{d}/external-class", headers=ns("alpha"), json={"data_class": "internal"}
    )
    r = await admin.post(f"/deployments/{d}/activate", headers=ns("alpha"))
    assert r.json()["status"] == "active", r.text
    found = await w.workflow("alpha").post(SEARCH, json={"query": QUESTION})
    body = found.json()
    assert [c["filename"] for c in body["result"]["citations"]] == ["faq.md"]
    assert body["result"]["withheld"] == {"count": 1, "reason": "runtime_class_exceeded"}
    assert "ten minutes" not in found.text and "vip" not in found.text.lower()
    assert body["data_class"] == "internal"
    denied = await events(session, AuditEventType.POLICY_DENIED, w.ns.namespaces["alpha"])
    last = denied[-1]
    assert (last.data_class, last.details["code"], last.details["runtime"], last.details["withheld"]) == (
        DataClass.CONFIDENTIAL, "runtime_class_exceeded", "dify", 1,
    )  # fmt: skip
    # reading the document by its id is refused the same way, with the reason
    r = await w.workflow("alpha").post(READ, json={"ref": secret.json()["id"]})
    assert (r.status_code, r.json()["code"], r.json()["withheld"]["count"]) == (
        403,
        "runtime_class_exceeded",
        1,
    )
    assert "ten minutes" not in r.text


# ---- the run ---------------------------------------------------------------------------------


async def test_one_workflow_run_is_one_execution_with_its_steps(w, session):
    run = await dify(w, "alpha").run({"ticket_id": TICKET["alpha"]})
    assert run.answers["note"].status == 200, run.answers["note"].body
    runs = await externals(session, w.deployments["alpha"])
    assert len(runs) == 1
    ex = runs[0]
    account = await session.get(ServiceAccount, ex.effective_principal_id)
    assert (ex.trigger, ex.correlation_id, ex.status, ex.finished_at) == (
        ExecutionTrigger.EXTERNAL, run.run_id, ExecutionStatus.RUNNING, None,
    )  # fmt: skip
    assert ex.initiated_by_principal_id == ex.effective_principal_id == account.id
    assert (account.deployment_id, account.display_name) == (
        uuid.UUID(w.deployments["alpha"]), "contract-support@alpha-svc",
    )  # fmt: skip
    detail = (
        await w.admin("alpha").get(f"/journal/executions/{ex.id}", headers=ns("alpha"))
    ).json()
    steps = detail["run"]["steps"]
    assert [(s["kind"], s["operation"] or s["model"]) for s in steps] == [
        ("tool", "conversation.read_thread"), ("tool", "contracts.search"),
        ("llm", "fake-alpha"), ("tool", "conversation.create_internal_note"),
    ]  # fmt: skip
    search, llm, note = steps[1], steps[2], steps[3]
    assert (search["decision"], search["sources"], search["documents"]) == (
        "permit", ["contracts"], [w.sla["alpha"]["id"]],
    )  # fmt: skip
    assert llm["decision"] == "permit" and llm["data_class"] == "confidential"
    assert (note["connection"], note["result_ids"]["article_id"], note["result_state"]) == (
        "alpha-queue", w.zammad.notes(1)[0]["id"], "done",
    )  # fmt: skip
    chain = detail["chain"][0]
    assert (chain["agent"], chain["revision_no"], chain["trigger"]) == (
        "contract-support",
        1,
        "external",
    )
    assert detail["run"]["deployment_id"] == w.deployments["alpha"]
    assert detail["run"]["service_account"] == "contract-support@alpha-svc"
    assert detail["run"]["deployment_key"] == w.keys["alpha"][:12] + "…"
    # no key, token or Connection secret anywhere in what the admin sees
    for secret in (w.keys["alpha"], "zammad-token-alpha"):
        assert secret not in json.dumps(detail)


async def test_claimed_initiator_is_kept_and_gives_no_rights(w, session):
    alpha = w.workflow("alpha")
    claimed = {
        "X-Yorath-Run": "r-claim",
        "X-Yorath-Claimed-Subject": "owner",
        "X-Yorath-Claimed-Thread": "zammad#2",
    }
    r = await alpha.post(READ, json={"ref": w.sla["beta"]["id"]}, headers=claimed)
    assert (r.status_code, r.json()["code"]) == (404, "not_found")  # still alpha's service account
    ok = await alpha.post(SEARCH, json={"query": QUESTION}, headers=claimed)
    assert ok.status_code == 200
    ex = (await externals(session, w.deployments["alpha"]))[-1]
    assert ex.claimed_context == {"subject": "owner", "thread": "zammad#2"}
    account = await session.get(ServiceAccount, ex.effective_principal_id)
    assert account is not None and account.deployment_id == uuid.UUID(w.deployments["alpha"])
    detail = (
        await w.admin("alpha").get(f"/journal/executions/{ex.id}", headers=ns("alpha"))
    ).json()
    assert (detail["run"]["claimed"], detail["run"]["claimed_note"]) == (
        {"subject": "owner", "thread": "zammad#2"}, "claimed, not verified",
    )  # fmt: skip


async def test_call_without_run_header_is_an_execution_of_its_own(w, session):
    alpha = w.workflow("alpha")
    for _ in range(2):
        assert (await alpha.post(SEARCH, json={"query": QUESTION})).status_code == 200
    runs = await externals(session, w.deployments["alpha"])
    assert [(r.correlation_id, r.status) for r in runs] == [(None, ExecutionStatus.SUCCEEDED)] * 2
    view = (
        await w.admin("alpha").get(f"/deployments/{w.deployments['alpha']}", headers=ns("alpha"))
    ).json()
    assert (view["external"]["runs"], view["external"]["uncorrelated"]) == (2, 2)


async def test_idle_run_is_closed_by_the_lock_holder_and_the_id_starts_a_new_run(
    w, session, sessions
):
    alpha = w.workflow("alpha")
    assert (
        await alpha.post(SEARCH, json={"query": QUESTION}, headers={"X-Yorath-Run": "r-idle"})
    ).status_code == 200
    first = (await externals(session, w.deployments["alpha"]))[-1]
    journal = w.app.state.journal
    # another process holds the lock: this one closes nothing
    async with sessions() as holder:
        assert await holder.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": IDLE_LOCK})
        async with sessions() as other:
            assert await close_idle(other, journal, 0) == 0
        await holder.rollback()
    assert (await session.get(Execution, first.id, populate_existing=True)).finished_at is None
    async with sessions() as leader:
        assert await close_idle(leader, journal, 0) == 1
    closed = await session.get(Execution, first.id, populate_existing=True)
    assert (closed.status, closed.finished_at is not None) == (ExecutionStatus.SUCCEEDED, True)
    finished = await events(session, AuditEventType.EXECUTION_FINISHED, w.ns.namespaces["alpha"])
    assert finished[-1].details["closed"] == "closed after the idle time of an external run"
    assert (
        await alpha.post(SEARCH, json={"query": QUESTION}, headers={"X-Yorath-Run": "r-idle"})
    ).status_code == 200
    second = (await externals(session, w.deployments["alpha"]))[-1]
    assert second.id != first.id and second.previous_execution_id == first.id
    assert (second.correlation_id, second.finished_at) == ("r-idle", None)
    # a fresh run is not idle yet
    async with sessions() as leader:
        assert await close_idle(leader, journal, 3600) == 0


# ---- idempotency -----------------------------------------------------------------------------


@pytest.mark.covers("INV-DAPI-3")
async def test_event_delivered_twice_writes_one_note(w, session):
    alpha = w.workflow("alpha")
    body = {"ticket_id": 1, "body": "Draft: one hour."}
    headers = {"Idempotency-Key": "evt-1", "X-Yorath-Run": "r-twice"}
    first = await alpha.post(NOTE, json=body, headers=headers)
    second = await alpha.post(NOTE, json=body, headers=headers)
    assert first.status_code == second.status_code == 200
    assert (first.json()["replayed"], second.json()["replayed"]) == (False, True)
    assert {**second.json(), "replayed": False} == first.json()
    assert [n["body"] for n in w.zammad.notes(1)] == ["Draft: one hour."]
    assert [r for r in w.zammad.requests if r[0] == "POST"] == [
        ("POST", "/api/v1/ticket_articles",
         {"ticket_id": 1, "body": "Draft: one hour.", "content_type": "text/plain", "type": "note", "internal": True}),
    ]  # fmt: skip
    replayed = await events(session, AuditEventType.TOOL_REPLAYED, w.ns.namespaces["alpha"])
    assert [(e.tool, e.details["idempotency_key"]) for e in replayed] == [
        ("zammad__create_internal_note", "evt-1")
    ]
    # the same key with another body is refused, and still nothing new is written
    other = await alpha.post(NOTE, json={**body, "body": "Other"}, headers=headers)
    assert (other.status_code, other.json()["code"]) == (422, "idempotency_key_reused")
    assert len(w.zammad.notes(1)) == 1
    records = (await session.scalars(select(IdempotencyRecord))).all()
    assert [(r.key, r.state.value) for r in records] == [("evt-1", "done")]


async def test_write_without_an_idempotency_key_is_refused(w):
    r = await w.workflow("alpha").post(NOTE, json={"ticket_id": 1, "body": "x"})
    assert (r.status_code, r.json()["code"]) == (400, "idempotency_key_required")
    assert w.zammad.notes(1) == [] and w.zammad.requests == []
    # anchor: a read needs none
    assert (await w.workflow("alpha").post(THREAD, json={"ticket_id": 1})).status_code == 200


@pytest.mark.covers("INV-DAPI-3")
async def test_repeat_after_a_timeout_is_result_unknown_and_writes_nothing(w, session):
    app = w.app
    manifest = app.state.manifest
    app.state.manifest = manifest.model_copy(
        update={"gateway": manifest.gateway.model_copy(update={"tool_timeout_seconds": 1})},
        deep=True,
    )
    gateway.install(app)  # the Gateway as the core builds it, with a short tool timeout
    w.zammad.stall = 3
    alpha = w.workflow("alpha")
    headers = {"Idempotency-Key": "evt-slow", "X-Yorath-Run": "r-slow"}
    body = {"ticket_id": 1, "body": "Slow draft"}
    first = await alpha.post(NOTE, json=body, headers=headers)
    assert (first.status_code, first.json()["code"]) == (504, "tool_timeout")
    posts = [r for r in w.zammad.requests if r[0] == "POST"]
    w.zammad.stall = 0
    second = await alpha.post(NOTE, json=body, headers=headers)
    assert (second.status_code, second.json()["code"]) == (409, "result_unknown")
    await asyncio.sleep(3)  # the stalled request of the first call ends on its own
    assert [r for r in w.zammad.requests if r[0] == "POST"] == posts  # no second write
    assert len(w.zammad.notes(1)) <= 1
    ex = (await externals(session, w.deployments["alpha"]))[-1]
    detail = (
        await w.admin("alpha").get(f"/journal/executions/{ex.id}", headers=ns("alpha"))
    ).json()
    states = [(s["operation"], s["result_state"]) for s in detail["run"]["steps"]]
    assert states == [
        ("conversation.create_internal_note", "unknown"), ("conversation.create_internal_note", "unknown"),
    ]  # fmt: skip
    record = await session.scalar(
        select(IdempotencyRecord).where(IdempotencyRecord.key == "evt-slow")
    )
    assert record.state.value == "unknown"


# ---- the journal -----------------------------------------------------------------------------


async def test_denied_step_shows_the_reason_without_the_foreign_resource(w, session):
    beta = w.workflow("beta")
    headers = {"X-Yorath-Run": "r-deny"}
    r = await beta.post("/api/v1/slots/hr/query", json={"question": "x"}, headers=headers)
    assert r.status_code == 403
    r = await beta.post(THREAD, json={"ticket_id": TICKET["alpha"]}, headers=headers)
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    assert QUESTION not in r.text and "Alpha" not in r.text
    ex = (await externals(session, w.deployments["beta"]))[-1]
    detail = (await w.admin("beta").get(f"/journal/executions/{ex.id}", headers=ns("beta"))).json()
    steps = detail["run"]["steps"]
    assert [(s["kind"], s["decision"], s["code"]) for s in steps] == [
        ("denied", "deny", "slot_not_bound"), ("tool", "permit", "not_found"),
    ]  # fmt: skip
    assert "slot hr is not bound" in steps[0]["reason"]
    assert QUESTION not in json.dumps(detail) and "Question of alpha" not in json.dumps(detail)
    # alpha's admin does not see beta's run
    r = await w.admin("alpha").get(f"/journal/executions/{ex.id}", headers=ns("alpha"))
    assert r.status_code == 404


# ---- criterion 17 ----------------------------------------------------------------------------


async def test_criterion_17_one_revision_two_namespaces(w, session, backends):
    """The whole criterion 17 except the real Dify and Zammad: the Dify DSL and the Python client
    answer the same ticket question in both Namespaces, with the same answers and refusals."""
    from yorath.control.model import AgentRevision

    py = python_client()
    revisions = {
        (await session.get(Deployment, uuid.UUID(w.deployments[s]))).agent_revision_id
        for s in ("alpha", "beta")
    }
    assert len(revisions) == 1  # one revision, only bindings and rights differ
    rev = await session.get(AgentRevision, revisions.pop())
    assert rev.front_matter["runtime"] == "dify"
    # alpha by Dify, beta by Python: one note each, with the own service level and source
    run = await dify(w, "alpha").run({"ticket_id": TICKET["alpha"]})
    assert run.answers["note"].status == 200, run.answers["note"].body
    status, answer = await py.answer_ticket(w.workflow("beta"), TICKET["beta"], "py-run-1")
    assert status == 200, answer
    for space, words in (("alpha", "one hour"), ("beta", "four hours")):
        notes = w.zammad.notes(TICKET[space])
        assert len(notes) == 1 and notes[0]["internal"] is True
        assert notes[0]["body"] == (
            f"{ANSWER[space]}\n\nSource: {space}-sla.md (document {w.sla[space]['id']})"
        )
        assert words in notes[0]["body"]
    # the same event again (Dify retries the run with its id): still one note
    again = DifyRun(w.app, DSL, run.env, run_id=run.run_id)
    await again.run({"ticket_id": TICKET["alpha"]})
    assert again.answers["note"].json()["replayed"] is True
    assert len(w.zammad.notes(TICKET["alpha"])) == 1
    # the same calls by both clients get the same answers
    for path, body in ((SEARCH, {"query": QUESTION}), (THREAD, {"ticket_id": TICKET["beta"]})):
        a = await w.workflow("beta").post(path, json=body)
        b = await raw(w, w.keys["beta"], "POST", path, body)
        assert (a.status_code, same(a.json())) == (b.status, same(b.json()))
    # beta's key with alpha's document, thread or connection, or a Namespace parameter
    refusals = [
        ("POST", READ, {"ref": w.sla["alpha"]["id"]}, {}, 404, "not_found"),
        ("POST", THREAD, {"ticket_id": TICKET["alpha"]}, {}, 404, "not_found"),
        ("POST", NOTE, {"ticket_id": TICKET["beta"], "body": "x", "connection": "alpha-queue"},
         {"Idempotency-Key": "c17"}, 422, "unexpected_scope"),
        ("POST", SEARCH + "?namespace=alpha", {"query": QUESTION}, {}, 422, "unexpected_scope"),
    ]  # fmt: skip
    for method, path, body, extra, status, code in refusals:
        a = await w.workflow("beta").request(method, path, json=body, headers=extra)
        b = await raw(w, w.keys["beta"], method, path, body, **extra)
        assert (a.status_code, a.json()["code"]) == (status, code), path
        assert (b.status, same(b.json())) == (a.status_code, same(a.json()))
        assert "one hour" not in a.text and QUESTION not in a.text
    reasons = [
        e["reason"]
        for e in (
            await w.admin("beta").get(
                "/journal/events", headers=ns("beta"), params={"decision": "deny"}
            )
        ).json()
    ]
    assert "foreign_namespace" in reasons
    # a channel that only reads, for a slot that writes notes: activation names the operation
    conn = w.connections["beta"]["id"]
    r = await w.admin("beta").patch(
        f"/connections/{conn}", headers=ns("beta"), json={"allowed_operations": ["read_thread"]}
    )
    assert r.status_code == 200
    view = (
        await w.admin("beta").get(f"/deployments/{w.deployments['beta']}", headers=ns("beta"))
    ).json()
    assert view["problems"] == [
        {"slot": "conversation", "code": "operation_not_allowed", "operation": "create_internal_note",
         "detail": "slot conversation: connection beta-queue does not allow create_internal_note"},
    ]  # fmt: skip
    # alpha's admin does not see beta's journal
    a_events = (
        await w.admin("alpha").get("/journal/events", headers=ns("alpha"), params={"limit": 200})
    ).json()
    assert {e["namespace"] for e in a_events} == {"alpha"}
    assert (await w.admin("alpha").get("/journal/events", headers=ns("beta"))).status_code == 403
    beta_ns = await session.scalar(select(Namespace).where(Namespace.name == "beta"))
    beta_runs = await externals(session, w.deployments["beta"])
    assert beta_runs and all(r.namespace_id == beta_ns.id for r in beta_runs)
    for run_row in beta_runs:
        r = await w.admin("alpha").get(f"/journal/executions/{run_row.id}", headers=ns("alpha"))
        assert r.status_code == 404
    # every step of both runs was a tool or model call of the Gateway: spans in their Namespace
    spans = (
        await session.scalars(
            select(TraceSpan).where(TraceSpan.kind.in_([SpanKind.TOOL, SpanKind.LLM]))
        )
    ).all()
    by_ns = {s.namespace_id for s in spans}
    assert by_ns == {w.ns.namespaces["alpha"], w.ns.namespaces["beta"]}


async def test_dify_dsl_calls_only_what_the_slots_offer(w):
    """The HTTP Request nodes of the DSL example name operations that ``GET /api/v1/slots``
    lists, with the key, the run header, and an idempotency key on the write."""
    listed = (await w.workflow("alpha").get("/api/v1/slots")).json()
    urls = {o["url"]: o for s in listed["slots"] for o in s["operations"]}
    nodes = http_nodes(DSL)
    assert list(nodes) == ["read_thread", "search", "note"]
    for node in nodes.values():
        path = node["url"].replace("{{#env.YORATH_URL#}}", "")
        assert path in urls, path
        headers = node["headers"]
        assert "Authorization:Bearer {{#env.YORATH_KEY#}}" in headers
        assert "X-Yorath-Run:{{#sys.workflow_run_id#}}" in headers
        needs_key = urls[path]["idempotency_key"] == "required"
        assert ("Idempotency-Key:" in headers) is needs_key


async def test_cli_issues_lists_and_revokes_keys_and_sets_the_ceilings(w, database_url):
    import os
    import subprocess
    import sys
    from pathlib import Path

    core = Path(__file__).resolve().parents[2]
    env = {**os.environ, "YORATH_DATABASE_URL": database_url,
           "YORATH_SECRET_KEY": w.app.state.settings.secret_key}  # fmt: skip

    def cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "yorath.cli", *args], cwd=core,
                              capture_output=True, text=True, env=env)  # fmt: skip

    made = cli("deploy", "key", "create", "contract-support", "-n", "alpha", "--expires-days", "30")
    assert made.returncode == 0, made.stderr
    token = made.stdout.strip()
    assert token.startswith("yrd_") and "shown once" in made.stderr
    assert (await w.caller(token).post(SEARCH, json={"query": QUESTION})).status_code == 200
    listed = cli("deploy", "key", "list", "contract-support", "-n", "alpha").stdout.splitlines()
    assert [line.split(":")[0] for line in listed] == [w.keys["alpha"][:12] + "…", token[:12] + "…"]
    assert "expires" in listed[1] and token not in "\n".join(listed)
    third = cli("deploy", "key", "create", "contract-support", "-n", "alpha")
    assert (third.returncode, third.stderr.strip().split(":")[0]) == (2, "error (too_many_keys)")
    revoked = cli("deploy", "key", "revoke", "contract-support", token[:12], "-n", "alpha")
    assert revoked.returncode == 0 and revoked.stdout.splitlines()[1].startswith(
        f"{token[:12]}…: revoked"
    )
    assert (await w.caller(token).post(SEARCH, json={"query": QUESTION})).status_code == 401
    lowered = cli("deploy", "external-class", "contract-support", "internal", "-n", "beta")
    assert lowered.returncode == 0 and lowered.stdout.startswith("beta/contract-support: degraded")
    runtimes = cli("runtime", "ceiling", "external", "public").stdout.splitlines()
    assert "dify: Dify, ceiling confidential" in runtimes
    assert "external: External workflow, ceiling public" in runtimes
    assert "native: Yorath agent loop, ceiling -" in runtimes
