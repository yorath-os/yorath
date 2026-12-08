"""World of the tool catalog: the Namespaces world, two third-party MCP servers registered by the
owner (``notes`` without Connections, ``helpdesk`` with one per queue), and an agent with a
channel slot and a tool slot, not deployed yet."""

from dataclasses import dataclass
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy import select

from tests.fixtures.mcp_server import ThirdPartyServer, helpdesk_server, notes_server
from tests.fixtures.namespaces import NsWorld, build, ns
from yorath.control.journal import AuditEvent, AuditEventType

DESK = "desk-agent"
DESK_MD = f"""---
name: {DESK}
description: Works on the tickets of its queue
runtime: native
mode: delegated
requires:
  conversation: {{kind: channel, operations: [read_thread, create_internal_note]}}
  notes: {{kind: tool, operations: [create_note], optional: true}}
  model: {{kind: model, max_class: restricted}}
triggers: [chat]
---
Read the ticket and leave an internal note.
"""
QUEUE_SCHEMA = {
    "type": "object",
    "required": ["queue"],
    "properties": {"queue": {"type": "string"}},
    "additionalProperties": False,
}


@dataclass
class CatalogWorld:
    ns: NsWorld
    notes: ThirdPartyServer
    helpdesk: ThirdPartyServer
    providers: dict[str, dict]  # name → ProviderOut of the registration

    @property
    def owner(self) -> AsyncClient:
        return self.ns.owner

    def op_id(self, ref: str) -> str:
        provider, _, name = ref.partition(".")
        return next(o["id"] for o in self.providers[provider]["operations"] if o["name"] == name)

    async def close(self) -> None:
        await self.ns.close()
        self.notes.stop()
        self.helpdesk.stop()


async def register(owner: AsyncClient, name: str, url: str, **extra) -> dict:
    r = await owner.post("/tools/providers", json={"name": name, "url": url, **extra})
    assert r.status_code == 201, r.text
    return r.json()


async def confirm(owner: AsyncClient, op_id: str, effect: str) -> dict:
    r = await owner.post(f"/tools/operations/{op_id}/confirm", json={"effect": effect})
    assert r.status_code == 200, r.text
    return r.json()


async def connect(
    admin: AsyncClient, space: str, name: str, allowed: list[str], *, secret: str | None = None,
    queue: str | None = None, data_class: str = "internal",
) -> dict:  # fmt: skip
    r = await admin.post(
        "/connections", headers=ns(space),
        json={"name": name, "provider": "helpdesk", "config": {"queue": queue or name},
              "secret": secret, "allowed_operations": allowed, "data_class": data_class},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


async def deploy_desk(owner: AsyncClient, space: str, bindings: dict[str, list[str]]) -> dict:
    """A draft Deployment of the desk agent and the answer of its activation."""
    r = await owner.post(
        "/deployments", headers=ns(space), json={"agent": DESK, "bindings": bindings}
    )
    assert r.status_code == 201, r.text
    return (await owner.post(f"/deployments/{r.json()['id']}/activate", headers=ns(space))).json()


async def build_catalog(session, make_app, tmp_path: Path) -> CatalogWorld:
    w = await build(session, make_app, tmp_path, extra={DESK: DESK_MD})
    notes, helpdesk = notes_server().start(), helpdesk_server().start()
    providers = {
        "notes": await register(w.owner, "notes", notes.url),
        "helpdesk": await register(
            w.owner, "helpdesk", helpdesk.url, requires_connection=True,
            config_schema=QUEUE_SCHEMA,
        ),
    }  # fmt: skip
    return CatalogWorld(w, notes, helpdesk, providers)


async def audit_of(session, kind: AuditEventType) -> list[AuditEvent]:
    return list(
        (
            await session.scalars(
                select(AuditEvent)
                .where(AuditEvent.event_type == kind)
                .order_by(AuditEvent.occurred_at, AuditEvent.id)
                .execution_options(populate_existing=True)
            )
        ).all()
    )
