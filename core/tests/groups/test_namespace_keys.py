"""API keys of a Namespace (change namespace-key-boundary): a key issued in a Namespace calls the
models granted to that Namespace and no other, from the day the Namespace is created."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from tests.fixtures.corpus import AGENTS_DIR
from tests.fixtures.egress import set_mode
from tests.fixtures.namespaces import build, grant_model, ns
from tests.fixtures.world import register_model
from yorath.control.journal import AuditEvent, AuditEventType
from yorath.control.model import DataClass, Execution, ExecutionTrigger, ModelProvider, User
from yorath.control.namespaces.service import create_namespace

pytestmark = pytest.mark.group
MODEL_API = (AGENTS_DIR / "model-api.md").read_text(encoding="utf-8")
REPLY = "model-answer-31"


def ask(model: str) -> dict:
    return {"model": model, "messages": [{"role": "user", "content": "hello"}]}


async def key_of(w, login: str, space: str) -> AsyncClient:
    r = await w.users[login].post("/api-keys", json={"name": "codex"}, headers=ns(space))
    assert r.status_code == 201, r.text
    return AsyncClient(
        transport=ASGITransport(app=w.app), base_url="http://test",
        headers={"Authorization": f"Bearer {r.json()['key']}"},
    )  # fmt: skip


@pytest.fixture
async def w(make_app, session, tmp_path, backends):
    """alpha and beta have ``local/default`` granted, ``shared`` has no model at all."""
    world = await build(session, make_app, tmp_path, extra={"model-api": MODEL_API})
    await register_model(
        session, "openrouter/default", ModelProvider.OPENROUTER, "fake-or",
        [DataClass.PUBLIC, DataClass.INTERNAL],
    )  # fmt: skip
    backends.reply = [REPLY]
    backends.chat.clear()
    yield world
    await world.close()


@pytest.mark.covers("INV-NS-1")
async def test_api_key_of_a_namespace_calls_only_the_models_granted_to_it(w, session, backends):
    alpha = await key_of(w, "alice", "alpha")
    listed = (await alpha.get("/v1/models")).json()
    assert [m["id"] for m in listed["data"]] == ["local/default"]
    r = await alpha.post("/v1/chat/completions", json=ask("local/default"))
    assert (r.status_code, r.json()["choices"][0]["message"]["content"]) == (200, REPLY)
    # the run is in the journal of the key's Namespace
    [run] = (
        await session.scalars(select(Execution).where(Execution.trigger == ExecutionTrigger.API))
    ).all()
    assert run.namespace_id == w.namespaces["alpha"]

    backends.chat.clear()
    r = await alpha.post("/v1/chat/completions", json=ask("openrouter/default"))
    assert (r.status_code, r.json()["error"]["code"]) == (403, "model_not_granted")
    assert backends.chat == []  # the external model was never called
    await alpha.aclose()


async def test_a_namespace_without_models_lists_none_and_calls_none(w, backends):
    shared = await key_of(w, "sam", "shared")
    r = await shared.get("/v1/models")
    assert (r.status_code, r.json()["data"]) == (200, [])
    r = await shared.post("/v1/chat/completions", json=ask("local/default"))
    assert (r.status_code, r.json()["error"]["code"]) == (403, "model_not_granted")
    assert backends.chat == []
    await shared.aclose()


async def test_a_namespace_made_by_another_process_works_without_a_restart(w, session):
    """``yorath namespace create`` runs outside the core: the core loads the policy set of the
    new Namespace at its first call instead of failing."""
    owner = await session.scalar(select(User).where(User.role == "owner"))
    await create_namespace(session, None, "gamma", actor=owner)  # no PDP of the app: the CLI
    await grant_model(w.owner, session, "gamma")
    r = await w.owner.post("/api-keys", json={"name": "codex"}, headers=ns("gamma"))
    assert r.status_code == 201, r.text
    gamma = AsyncClient(
        transport=ASGITransport(app=w.app), base_url="http://test",
        headers={"Authorization": f"Bearer {r.json()['key']}"},
    )  # fmt: skip
    r = await gamma.post("/v1/chat/completions", json=ask("local/default"))
    assert (r.status_code, r.json()["choices"][0]["message"]["content"]) == (200, REPLY)
    await gamma.aclose()


@pytest.mark.covers("INV-KEY-1")
async def test_api_key_of_a_namespace_with_a_gateway_works_only_through_it(w, session, backends):
    """The API key of a user follows the same rule as a Deployment key; a key of ``default``,
    where no gateway is, works directly and never through the gateway of a Namespace."""
    alpha = await key_of(w, "alice", "alpha")
    assert (await alpha.get("/v1/models")).status_code == 200  # the gateway is off: directly
    keys = {}
    for space, admin in (("alpha", "alice"), ("beta", "bob")):
        assert (await set_mode(w.users[admin], space, "enforce")).status_code == 200
        keys[space] = await w.app.state.secrets.get(f"egress/gateway-key/{w.namespaces[space]}")
    gw = "X-Yorath-Gateway-Key"
    backends.chat.clear()
    for call, code in (
        (alpha.get("/v1/models"), "gateway_required"),
        (alpha.post("/v1/chat/completions", json=ask("local/default")), "gateway_required"),
        (alpha.get("/v1/models", headers={gw: "alpha"}), "gateway_required"),
        (alpha.get("/v1/models", headers={gw: keys["beta"]}), "key_of_another_namespace"),
    ):
        r = await call
        assert (r.status_code, r.json()["error"]["code"]) == (403, code)
    assert backends.chat == []
    own = {gw: keys["alpha"]}
    r = await alpha.post("/v1/chat/completions", json=ask("local/default"), headers=own)
    assert (r.status_code, r.json()["choices"][0]["message"]["content"]) == (200, REPLY)

    r = await w.owner.post("/api-keys", json={"name": "infrastructure"})  # a key of default
    general = AsyncClient(
        transport=ASGITransport(app=w.app), base_url="http://test",
        headers={"Authorization": f"Bearer {r.json()['key']}"},
    )  # fmt: skip
    assert (await general.get("/v1/models")).status_code == 200  # directly: its normal use
    r = await general.get("/v1/models", headers=own)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "key_of_another_namespace")
    for c in (alpha, general):
        await c.aclose()


@pytest.mark.covers("INV-KEY-1", "INV-NS-1")
async def test_an_admin_reads_and_revokes_every_api_key_of_its_namespace_and_no_other(w, session):
    keys = {
        who: await w.users[who].post("/api-keys", json={"name": name}, headers=ns(space))
        for who, name, space in (
            ("alice", "codex", "alpha"), ("eve", "bot", "alpha"), ("bob", "other", "beta")
        )
    }  # fmt: skip
    assert {r.status_code for r in keys.values()} == {201}
    eve_key = keys["eve"].json()
    listed = await w.users["alice"].get("/api-keys/namespace", headers=ns("alpha"))
    assert listed.status_code == 200, listed.text
    assert sorted((k["name"], k["login"], k["models"]) for k in listed.json()) == [
        ("bot", "eve", None), ("codex", "alice", None),
    ]  # fmt: skip
    assert "key" not in listed.json()[0] and "token_hash" not in listed.json()[0]
    assert eve_key["key"] not in listed.text
    # an editor is refused the list of the Namespace and still reads her own keys
    assert (await w.users["eve"].get("/api-keys/namespace", headers=ns("alpha"))).status_code == 403
    own = await w.users["eve"].get("/api-keys", headers=ns("alpha"))
    assert [k["name"] for k in own.json()] == ["bot"]

    caller = AsyncClient(
        transport=ASGITransport(app=w.app), base_url="http://test",
        headers={"Authorization": f"Bearer {eve_key['key']}"},
    )  # fmt: skip
    path = f"/api-keys/namespace/{eve_key['id']}"
    # the admin of beta: the key of alpha is a missing one and goes on working
    assert (await w.users["bob"].delete(path, headers=ns("beta"))).status_code == 404
    assert (await caller.get("/v1/models")).status_code == 200
    assert (await w.users["eve"].delete(path, headers=ns("alpha"))).status_code == 403
    assert (await w.users["alice"].delete(path, headers=ns("alpha"))).status_code == 204
    assert (await caller.get("/v1/models")).status_code == 401
    await caller.aclose()
    alice = await session.scalar(select(User).where(User.login == "alice"))
    revoked = (
        await session.scalars(
            select(AuditEvent).where(AuditEvent.event_type == AuditEventType.SECRET_REVOKED)
        )
    ).all()
    assert [
        (e.namespace_id, e.actor_principal_id, e.details["name"], e.details["kind"])
        for e in revoked
    ] == [(w.namespaces["alpha"], alice.id, "bot", "api_key")]
    left = (await w.users["alice"].get("/api-keys/namespace", headers=ns("alpha"))).json()
    assert sorted((k["name"], k["revoked_at"] is None) for k in left) == [
        ("bot", False), ("codex", True),
    ]  # fmt: skip


async def test_models_of_a_namespace_are_the_granted_ones_and_the_owner_sees_what_to_grant(w):
    def shown(r):
        assert r.status_code == 200, r.text
        return [
            (m["name"], m["provider"], m["external"], m["data_classes"], m["grant_id"] is not None)
            for m in r.json()
        ]

    local = ("local/default", "ollama", False, ["public", "internal", "confidential", "restricted"])
    outside = ("openrouter/default", "openrouter", True, ["public", "internal"])
    assert shown(await w.users["alice"].get("/grants/models", headers=ns("alpha"))) == [
        (*local, True)
    ]
    assert shown(await w.users["sam"].get("/grants/models", headers=ns("shared"))) == []
    assert (await w.users["eve"].get("/grants/models", headers=ns("alpha"))).status_code == 403
    seen = shown(await w.owner.get("/grants/models", headers=ns("alpha")))
    assert [m for m in seen if m[0] in ("local/default", "openrouter/default")] == [
        (*local, True), (*outside, False),
    ]  # fmt: skip
    listed = (await w.owner.get("/grants/models", headers=ns("alpha"))).json()
    model = next(m for m in listed if m["name"] == "openrouter/default")
    granted = await w.owner.post(
        "/grants",
        json={"resource_kind": "model_resource", "resource_id": model["id"],
              "to_namespace": "alpha", "operations": ["invoke"]},
    )  # fmt: skip
    assert granted.status_code == 201, granted.text
    assert shown(await w.users["alice"].get("/grants/models", headers=ns("alpha"))) == [
        (*local, True), (*outside, True),
    ]  # fmt: skip
    assert shown(await w.users["bob"].get("/grants/models", headers=ns("beta"))) == [(*local, True)]
