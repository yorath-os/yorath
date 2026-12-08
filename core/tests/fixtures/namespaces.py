"""World of Namespaces: ``alpha``, ``beta`` and ``shared``, their admins and an editor, a source
``contracts`` in ``alpha`` and ``beta``, ``regulations`` in ``shared``, and one revision of an agent
deployed in ``alpha`` and ``beta`` through the Deployment API: slot ``docs`` bound to the
``contracts`` of each Namespace, ``model`` to ``local/default`` granted by the owner."""

import uuid
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from tests.fixtures.corpus import OWNER
from tests.fixtures.world import register_model
from yorath.control.agents.loader import sync_agents_dir
from yorath.control.model import (
    DataClass,
    ExecutionTrigger,
    ModelProvider,
    ModelResource,
    Namespace,
    User,
)
from yorath.enforcement.gateway import load_agent, open_context

HEADER = "X-Yorath-Namespace"
AGENT = "ns-reader"
AGENT_MD = f"""---
name: {AGENT}
description: Reads documents of its Namespace
runtime: native
mode: delegated
requires:
  docs: {{kind: data, operations: [search, read], max_class: restricted}}
  model: {{kind: model, max_class: restricted}}
triggers: [chat]
---
Answer from the documents.
"""
CONTRACT_MD = "# Contract\n\nThe alpha supply contract runs until 2027 with penalty 7 percent.\n"
BETA_MD = "# Contract\n\nThe beta service contract is renewed every year.\n"
REGULATIONS_MD = (
    "# Regulations\n\nEvery incident is reported within 24 hours to the duty officer.\n"
)
PEOPLE = {
    "alice": ("alpha", ["admin"]),
    "bob": ("beta", ["admin"]),
    "eve": ("alpha", ["editor"]),
    "sam": ("shared", ["admin"]),
}


def ns(name: str) -> dict[str, str]:
    return {HEADER: name}


@dataclass
class NsWorld:
    app: object
    owner: AsyncClient
    users: dict[str, AsyncClient]
    namespaces: dict[str, uuid.UUID]
    assets: dict[str, dict] = field(default_factory=dict)  # "alpha/contracts" → AssetOut
    docs: dict[str, dict] = field(default_factory=dict)  # "alpha/contracts" → DocumentOut
    deployments: dict[str, str] = field(default_factory=dict)  # "alpha" → Deployment id
    model_grants: dict[str, dict] = field(default_factory=dict)  # "alpha" → GrantOut

    async def close(self) -> None:
        await self.owner.aclose()
        for c in self.users.values():
            await c.aclose()


def client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def upload(api: AsyncClient, space: str, asset_id: str, name: str, text: str):
    return await api.post(
        f"/data/assets/{asset_id}/documents", headers=ns(space),
        files={"file": (name, text.encode(), "text/markdown")},
    )  # fmt: skip


async def deploy(owner: AsyncClient, space: str, bindings: dict[str, list[str]]) -> dict:
    """The agent's Deployment in a Namespace, created and activated by its admin (the owner)."""
    r = await owner.post(
        "/deployments", headers=ns(space), json={"agent": AGENT, "bindings": bindings}
    )
    assert r.status_code == 201, r.text
    r = await owner.post(f"/deployments/{r.json()['id']}/activate", headers=ns(space))
    assert r.status_code == 200, r.text
    return r.json()


async def bind(w: NsWorld, space: str, bindings: dict[str, list[str]]) -> dict:
    r = await w.owner.put(
        f"/deployments/{w.deployments[space]}/bindings", headers=ns(space),
        json={"bindings": bindings},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()


async def grant_model(owner: AsyncClient, session, space: str) -> dict:
    model_id = await session.scalar(
        select(ModelResource.id).where(ModelResource.name == "local/default")
    )
    r = await owner.post(
        "/grants",
        json={"resource_kind": "model_resource", "resource_id": str(model_id),
              "to_namespace": space, "operations": ["invoke"]},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


async def build(session, make_app, tmp_path: Path, extra: dict[str, str] | None = None) -> NsWorld:
    """``extra``: more agent files {name: text}, synced but not deployed."""
    agents = tmp_path / "agents"
    agents.mkdir()
    (agents / f"{AGENT}.md").write_text(AGENT_MD, encoding="utf-8")
    for name, text in (extra or {}).items():
        (agents / f"{name}.md").write_text(text, encoding="utf-8")
    app = make_app(
        documents_dir=tmp_path / "docs", agents_dir=agents,
        secret_key=Fernet.generate_key().decode(),
    )  # fmt: skip
    owner = client(app)
    assert (await owner.post("/auth/setup", json=OWNER)).status_code == 201
    await sync_agents_dir(session, agents)
    await register_model(
        session, "local/embeddings", ModelProvider.OLLAMA, "fake-embed", list(DataClass)
    )
    await register_model(
        session, "local/default", ModelProvider.OLLAMA, "fake-chat", list(DataClass),
        is_default=True,
    )  # fmt: skip
    for name in ("alpha", "beta", "shared"):
        assert (await owner.post("/namespaces", json={"name": name})).status_code == 201
    ids = {n.name: n.id for n in (await session.scalars(select(Namespace))).all()}
    users: dict[str, AsyncClient] = {}
    for login, (space, roles) in PEOPLE.items():
        body = {"login": login, "password": f"{login}-pass-1", "display_name": login.title()}
        assert (await owner.post("/users", json=body, headers=ns(space))).status_code == 201
        r = await owner.put(f"/namespaces/{space}/members/{login}", json={"roles": roles})
        assert r.status_code == 200, r.text
        c = client(app)
        assert (
            await c.post("/auth/login", json={"login": login, "password": body["password"]})
        ).status_code == 200
        users[login] = c
    w = NsWorld(app, owner, users, ids)
    for space, admin, asset, cls, text, filename in (
        ("alpha", "alice", "contracts", "confidential", CONTRACT_MD, "alpha-contract.md"),
        ("beta", "bob", "contracts", "confidential", BETA_MD, "beta-contract.md"),
        ("shared", "sam", "regulations", "internal", REGULATIONS_MD, "regulations.md"),
    ):
        r = await users[admin].post(
            "/data/assets", headers=ns(space),
            json={"name": asset, "data_class": cls,
                  "access_rules": {"roles": ["owner", "member"], "departments": []}},
        )  # fmt: skip
        assert r.status_code == 201, r.text
        w.assets[f"{space}/{asset}"] = r.json()
        d = await upload(users[admin], space, r.json()["id"], filename, text)
        assert d.status_code == 201, d.text
        w.docs[f"{space}/{asset}"] = d.json()
    await app.state.indexer.wait_all()
    for space in ("alpha", "beta"):
        w.model_grants[space] = await grant_model(owner, session, space)
        deployed = await deploy(owner, space, {"docs": ["contracts"], "model": ["local/default"]})
        w.deployments[space] = deployed["id"]
    return w


async def run_in(app, session, space_id: uuid.UUID, login: str | None = None, agent: str = AGENT):
    """An Execution of the agent in a Namespace on behalf of the owner or a user."""
    who = await session.scalar(
        select(User).where(User.login == login)
        if login
        else select(User).where(User.role == "owner")
    )
    row, rev, card, body, deployment = await load_agent(
        session, agent, app.state.settings.agents_dir, space_id
    )
    ctx = await open_context(
        session, app.state.journal, agent=row, revision=rev, card=card, body=body,
        deployment=deployment, actor=who, effective_principal=who,
        trigger=ExecutionTrigger.USER_MESSAGE,
    )  # fmt: skip
    app.state.contexts.add(ctx)
    return ctx
