"""Helpers of the Namespace egress groups: the audit of a kind, resources and the gateway mode."""

from sqlalchemy import select

from tests.fixtures.namespaces import ns
from yorath.control.journal import AuditEvent, AuditEventType

CRM = {
    "name": "crm",
    "kind": "external_service",
    "hosts": ["crm.alpha.yorath.internal"],
    "upstream": "https://crm.example.com",
    "auth_scheme": "bearer",
    "secret": "crm-s3cr3t-value-41",
    "access": "read",
}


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


async def add_resource(api, space: str, **body):
    return await api.post("/egress/resources", headers=ns(space), json=body)


async def set_mode(api, space: str, mode: str):
    return await api.put("/egress/mode", headers=ns(space), json={"mode": mode})


async def gateway_world(session, make_app, tmp_path, extra: dict[str, str] | None = None):
    """Namespaces ``alpha`` and ``beta`` with their gateways on (mode ``enforce``), a token each,
    the resource ``crm`` in ``alpha``. Returns the world, the gateway keys and the tokens."""
    from tests.fixtures.namespaces import build

    w = await build(session, make_app, tmp_path, extra)
    keys, tokens = {}, {}
    for space, admin in (("alpha", "alice"), ("beta", "bob")):
        api = w.users[admin]
        assert (await set_mode(api, space, "enforce")).status_code == 200
        tokens[space] = (await api.post("/egress/token", headers=ns(space))).json()["token"]
        keys[space] = await w.app.state.secrets.get(f"egress/gateway-key/{w.namespaces[space]}")
    assert (await add_resource(w.users["alice"], "alpha", **CRM)).status_code == 201
    return w, keys, tokens


def gw(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}
