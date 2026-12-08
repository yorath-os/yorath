"""World of the operations API (decision 50, criterion 17): the Namespaces world, one revision of the
``contract-support`` template of the docs deployed in ``alpha`` and ``beta``. Each Namespace has
its contracts (with its own service level), its Zammad queue behind the connector of the
distribution, its own model, and a Deployment key issued by its admin. Zammad is fake (a third
party); the connector, the core and the database are real."""

from dataclasses import dataclass, field
from pathlib import Path

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from tests.fixtures.namespaces import NsWorld, build, ns, upload
from tests.fixtures.world import register_model
from tests.fixtures.zammad import CONFIG_SCHEMA, ZAMMAD_URL, Connector, FakeZammad
from yorath.control.model import DataClass, ModelProvider, ModelResource

REPO = Path(__file__).resolve().parents[3]
EXAMPLES = REPO / "docs" / "agents" / "examples"
SUPPORT = "contract-support"
SUPPORT_MD = (EXAMPLES / "contract-support.md").read_text(encoding="utf-8")
QUESTION = "What is the response time for a support request?"
SLA = {
    "alpha": "# Service levels\n\nThe response time for a support request is one hour.\n",
    "beta": "# Service levels\n\nThe response time for a support request is four hours.\n",
}
ANSWER = {"alpha": "The response time is one hour.", "beta": "The response time is four hours."}
MODEL = {"alpha": ("local/alpha-chat", "fake-alpha"), "beta": ("local/beta-chat", "fake-beta")}
TICKET = {"alpha": 1, "beta": 2}
GROUP = {"alpha": "Alpha", "beta": "Beta"}
# the alpha token reads its group only; the beta token is an admin token that reads every group:
# the connector, not Zammad, keeps a Connection to its queue
TOKEN = {"alpha": "zammad-token-alpha", "beta": "zammad-token-beta"}
ADMIN = {"alpha": "alice", "beta": "bob"}


@dataclass
class ApiWorld:
    ns: NsWorld
    zammad: FakeZammad
    connector: Connector
    keys: dict[str, str] = field(default_factory=dict)  # "alpha" → yrd_…
    key_ids: dict[str, str] = field(default_factory=dict)
    deployments: dict[str, str] = field(default_factory=dict)
    sla: dict[str, dict] = field(default_factory=dict)  # "alpha" → DocumentOut of the SLA
    connections: dict[str, dict] = field(default_factory=dict)
    operations: dict[str, str] = field(default_factory=dict)  # name → operation id
    _clients: list[AsyncClient] = field(default_factory=list)

    @property
    def app(self):
        return self.ns.app

    def admin(self, space: str) -> AsyncClient:
        return self.ns.users[ADMIN[space]]

    def caller(self, key: str) -> AsyncClient:
        """An HTTP client of a workflow with a Deployment key (or any bearer value)."""
        c = AsyncClient(
            transport=ASGITransport(app=self.app), base_url="http://test",
            headers={"Authorization": f"Bearer {key}"},
        )  # fmt: skip
        self._clients.append(c)
        return c

    def workflow(self, space: str) -> AsyncClient:
        return self.caller(self.keys[space])

    async def close(self) -> None:
        for c in self._clients:
            await c.aclose()
        await self.ns.close()
        self.connector.stop()


async def grant(owner: AsyncClient, session, model: str, space: str) -> None:
    model_id = await session.scalar(select(ModelResource.id).where(ModelResource.name == model))
    r = await owner.post(
        "/grants",
        json={"resource_kind": "model_resource", "resource_id": str(model_id),
              "to_namespace": space, "operations": ["invoke"]},
    )  # fmt: skip
    assert r.status_code == 201, r.text


async def issue_key(admin: AsyncClient, space: str, deployment_id: str, **body) -> dict:
    r = await admin.post(f"/deployments/{deployment_id}/keys", headers=ns(space), json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def deploy_support(
    admin: AsyncClient, space: str, bindings: dict[str, list[str]], *, activate: bool = True
) -> dict:
    r = await admin.post(
        "/deployments", headers=ns(space), json={"agent": SUPPORT, "bindings": bindings}
    )
    assert r.status_code == 201, r.text
    if not activate:
        return r.json()
    return (await admin.post(f"/deployments/{r.json()['id']}/activate", headers=ns(space))).json()


async def build_api_world(session, make_app, tmp_path: Path, backends) -> ApiWorld:
    w = await build(session, make_app, tmp_path, extra={SUPPORT: SUPPORT_MD})
    zammad = FakeZammad(tokens={TOKEN["alpha"]: {GROUP["alpha"]}, TOKEN["beta"]: None})
    for space in ("alpha", "beta"):
        zammad.ticket(TICKET[space], GROUP[space], f"Question of {space}", QUESTION)
    connector = Connector(zammad).start()
    api = ApiWorld(w, zammad, connector)
    owner = w.owner
    for space in ("alpha", "beta"):
        d = await upload(
            api.admin(space), space, w.assets[f"{space}/contracts"]["id"], f"{space}-sla.md",
            SLA[space],
        )  # fmt: skip
        assert d.status_code == 201, d.text
        api.sla[space] = d.json()
        name, model_id = MODEL[space]
        await register_model(session, name, ModelProvider.OLLAMA, model_id, list(DataClass))
        await grant(owner, session, name, space)
    await w.app.state.indexer.wait_all()
    backends.reply_by_model = {MODEL[s][1]: [ANSWER[s]] for s in ("alpha", "beta")}
    # the owner lets the Dify runtime receive contracts
    r = await owner.put("/runtime-types/dify", json={"max_data_class": "confidential"})
    assert r.status_code == 200, r.text
    r = await owner.post(
        "/tools/providers",
        json={"name": "zammad", "url": connector.url, "requires_connection": True,
              "config_schema": CONFIG_SCHEMA},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    for op in r.json()["operations"]:
        api.operations[op["name"]] = op["id"]
        effect = "read" if op["name"] == "read_thread" else "write"
        c = await owner.post(f"/tools/operations/{op['id']}/confirm", json={"effect": effect})
        assert c.status_code == 200, c.text
    for space in ("alpha", "beta"):
        admin = api.admin(space)
        r = await admin.post(
            "/connections", headers=ns(space),
            json={"name": f"{space}-queue", "provider": "zammad",
                  "config": {"url": ZAMMAD_URL, "group": GROUP[space]}, "secret": TOKEN[space],
                  "allowed_operations": ["read_thread", "create_internal_note"],
                  "data_class": "confidential"},
        )  # fmt: skip
        assert r.status_code == 201, r.text
        api.connections[space] = r.json()
        made = await deploy_support(
            admin, space,
            {"contracts": ["contracts"], "conversation": [f"{space}-queue"],
             "model": [MODEL[space][0]]},
        )  # fmt: skip
        assert made["status"] == "active", made
        api.deployments[space] = made["id"]
        key = await issue_key(admin, space, made["id"])
        api.keys[space], api.key_ids[space] = key["key"], key["id"]
    return api
