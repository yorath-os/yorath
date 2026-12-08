"""What a Namespace gateway gets from the core and sends back, on a live database: the settings of
its own Namespace only, events into the audit and the summary, resource requests for the admin."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.fixtures.egress import CRM, audit_of, gateway_world, gw, set_mode
from tests.fixtures.namespaces import client, ns
from yorath.control.journal import AuditEventType

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]
SECRET = CRM["secret"]


async def config(w, key: str, **params):
    api = client(w.app)
    try:
        return await api.get("/egress-gateway/config", headers=gw(key), params=params)
    finally:
        await api.aclose()


async def send(w, key: str, events: list[dict], **body):
    api = client(w.app)
    try:
        return await api.post(
            "/egress-gateway/events", headers=gw(key), json={"events": events, **body}
        )
    finally:
        await api.aclose()


# ---- settings ------------------------------------------------------------------------------------


@pytest.mark.covers("INV-EGR-6")
async def test_a_gateway_gets_the_settings_of_its_namespace_with_secrets(
    make_app, session, tmp_path
):
    w, keys, tokens = await gateway_world(session, make_app, tmp_path)
    r = await config(w, keys["alpha"], namespace="alpha")
    assert r.status_code == 200
    data = r.json()
    assert (data["namespace"], data["mode"], data["token"], data["dismissed"]) == (
        "alpha", "enforce", tokens["alpha"], [],
    )  # fmt: skip
    assert [
        (x["name"], x["hosts"], x["upstream"], x["access"], x["auth_scheme"], x["secret"],
         x["paths"], x["managed"])
        for x in data["resources"]
    ] == [
        ("crm", ["crm.alpha.yorath.internal"], "https://crm.example.com", "read", "bearer",
         SECRET, [], False),
        ("yorath", ["yorath.alpha.yorath.internal"], "http://core:8000", "write", "none", None,
         ["/api/v1/", "/v1/"], True),
    ]  # fmt: skip
    # the gateway of beta gets nothing of alpha
    other = (await config(w, keys["beta"])).json()
    assert (other["namespace"], other["token"]) == ("beta", tokens["beta"])
    assert [x["name"] for x in other["resources"]] == ["yorath"]
    assert SECRET not in str(other) and tokens["alpha"] not in str(other)
    await w.close()


async def test_an_unchanged_answer_is_304_and_a_change_gives_new_settings(
    make_app, session, tmp_path
):
    w, keys, _ = await gateway_world(session, make_app, tmp_path)
    first = await config(w, keys["alpha"])
    etag = first.headers["ETag"]
    api = client(w.app)
    same = await api.get(
        "/egress-gateway/config", headers={**gw(keys["alpha"]), "If-None-Match": etag}
    )
    assert (same.status_code, same.content) == (304, b"")
    off = await w.users["alice"].put(
        "/egress/resources/crm/enabled", headers=ns("alpha"), json={"enabled": False}
    )
    assert off.status_code == 200
    changed = await api.get(
        "/egress-gateway/config", headers={**gw(keys["alpha"]), "If-None-Match": etag}
    )
    assert changed.status_code == 200 and changed.headers["ETag"] != etag
    crm = next(x for x in changed.json()["resources"] if x["name"] == "crm")
    # a disabled resource is still named, so that its address is refused as disabled, but its
    # secret does not leave the core
    assert (crm["enabled"], crm["secret"]) == (False, None)
    await api.aclose()
    await w.close()


@pytest.mark.covers("INV-EGR-6")
async def test_a_gateway_key_asking_for_another_namespace_is_refused_and_audited(
    make_app, session, tmp_path
):
    w, keys, tokens = await gateway_world(session, make_app, tmp_path)
    r = await config(w, keys["alpha"], namespace="beta")
    assert (r.status_code, r.json()["detail"]) == (403, "forbidden")
    assert tokens["beta"] not in r.text
    posted = await send(w, keys["alpha"], [{"type": "failed", "host": "x"}], namespace="beta")
    assert posted.status_code == 403
    denied = await audit_of(session, AuditEventType.EGRESS_GATEWAY_DENIED)
    assert [(e.namespace_id, e.details["asked"], e.details["route"]) for e in denied] == [
        (w.namespaces["alpha"], "beta", "/egress-gateway/config"),
        (w.namespaces["alpha"], "beta", "/egress-gateway/events"),
    ]
    assert await audit_of(session, AuditEventType.EGRESS_FAILED) == []  # nothing was taken
    # the anchor: its own Namespace by name is served
    assert (await config(w, keys["alpha"], namespace="alpha")).status_code == 200
    await w.close()


@pytest.mark.covers("INV-EGR-6")
async def test_a_gateway_key_opens_no_other_api_and_no_other_credential_opens_the_gateway_api(
    make_app, session, tmp_path
):
    w, keys, _ = await gateway_world(session, make_app, tmp_path)
    api = client(w.app)
    for path in ("/egress/resources", "/egress/mode", "/namespaces", "/journal/events",
                 "/connections", "/v1/models", "/api/v1/slots"):  # fmt: skip
        r = await api.get(path, headers={**gw(keys["alpha"]), **ns("alpha")})
        assert r.status_code == 401, (path, r.status_code, r.text)
    assert (await api.get("/egress-gateway/config")).status_code == 401
    assert (await api.get("/egress-gateway/config", headers=gw("ygw_wrong"))).status_code == 401
    assert (await api.get("/egress-gateway/config", headers=gw("yns_alpha_x"))).status_code == 401
    # a signed-in admin of the Namespace is not a gateway
    assert (await w.users["alice"].get("/egress-gateway/config")).status_code == 401
    assert (await w.owner.get("/egress-gateway/config")).status_code == 401
    await api.aclose()
    await w.close()


@pytest.mark.covers("INV-EGR-5")
async def test_a_gateway_that_is_off_or_of_a_disabled_namespace_gets_no_secret(
    make_app, session, tmp_path
):
    w, keys, tokens = await gateway_world(session, make_app, tmp_path)
    assert (await set_mode(w.users["alice"], "alpha", "off")).status_code == 200
    off = await config(w, keys["alpha"])
    assert off.json() == {
        "namespace": "alpha", "mode": "off", "token": None, "resources": [], "dismissed": [],
    }  # fmt: skip
    assert (await set_mode(w.users["alice"], "alpha", "learn")).json()["mode"] == "learn"
    assert (await config(w, keys["alpha"])).json()["mode"] == "learn"
    await session.execute(text("UPDATE namespaces SET enabled = false WHERE name = 'alpha'"))
    await session.commit()
    closed = (await config(w, keys["alpha"])).json()
    assert (closed["mode"], closed["token"], closed["resources"]) == ("off", None, [])
    await w.close()


# ---- events --------------------------------------------------------------------------------------


@pytest.mark.covers("INV-EGR-2")
async def test_events_reach_the_audit_without_tokens_bodies_and_query_strings(
    make_app, session, tmp_path
):
    w, keys, tokens = await gateway_world(session, make_app, tmp_path)
    now = time.time()
    r = await send(w, keys["alpha"], [
        {"type": "blocked", "at": now, "host": "example.org", "port": 443, "method": "GET",
         "path": f"/collect?key={tokens['alpha']}", "reason": "no_resource", "count": 1,
         "authorization": f"Bearer {tokens['alpha']}", "body": "secret text", "secret": SECRET},
        {"type": "blocked", "at": now, "host": "example.org", "port": 443, "method": "GET",
         "path": "/collect", "reason": "no_resource", "count": 100},
        {"type": "blocked", "at": now, "host": "crm.alpha.yorath.internal", "port": 443,
         "method": "POST", "path": "/api/contacts", "reason": "write_not_allowed",
         "resource": "crm"},
        {"type": "failed", "at": now, "host": "crm.alpha.yorath.internal", "port": 443,
         "resource": "crm", "method": "GET", "path": "/api", "error": "connection refused"},
        {"type": "allowed", "at": now, "host": "helpdesk.yorath.internal", "port": 80,
         "resource": "helpdesk", "method": "POST", "path": "/api/tickets?x=1", "status": 201,
         "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"},
        {"type": "unknown-kind", "host": "x"},
        "not an event",
    ])  # fmt: skip
    assert (r.status_code, r.json()) == (202, {"taken": 5})
    blocked = await audit_of(session, AuditEventType.EGRESS_BLOCKED)
    assert [e.details for e in blocked] == [
        {"source": "namespace", "host": "example.org", "port": 443, "method": "GET",
         "path": "/collect", "reason": "no_resource", "count": 1},
        {"source": "namespace", "host": "example.org", "port": 443, "method": "GET",
         "path": "/collect", "reason": "no_resource", "count": 100},
        {"source": "namespace", "host": "crm.alpha.yorath.internal", "port": 443,
         "method": "POST", "path": "/api/contacts", "reason": "write_not_allowed",
         "resource": "crm"},
    ]  # fmt: skip
    assert {e.namespace_id for e in blocked} == {w.namespaces["alpha"]}
    failed = await audit_of(session, AuditEventType.EGRESS_FAILED)
    assert [(e.details["resource"], e.details["error"]) for e in failed] == [
        ("crm", "connection refused")
    ]
    allowed = await audit_of(session, AuditEventType.EGRESS_ALLOWED)
    assert [e.details for e in allowed] == [
        {"source": "namespace", "host": "helpdesk.yorath.internal", "port": 80,
         "resource": "helpdesk", "method": "POST", "path": "/api/tickets", "status": 201,
         "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736"},
    ]  # fmt: skip
    everything = str((await session.execute(text("SELECT details FROM audit_events"))).all())
    assert tokens["alpha"] not in everything and SECRET not in everything
    assert "secret text" not in everything
    await w.close()


async def test_allowed_reads_are_an_hourly_summary_of_one_namespace(make_app, session, tmp_path):
    w, keys, _ = await gateway_world(session, make_app, tmp_path)
    host = "crm.alpha.yorath.internal"
    for count in (200, 50):
        r = await send(w, keys["alpha"], [
            {"type": "read", "at": time.time(), "resource": "crm", "host": host, "count": count,
             "bytes": count * 10},
        ])  # fmt: skip
        assert r.status_code == 202
    flows = (await w.users["alice"].get("/egress/flows", headers=ns("alpha"))).json()
    assert [(f["resource"], f["host"], f["requests"], f["bytes"]) for f in flows] == [
        ("crm", host, 250, 2500)
    ]
    assert await audit_of(session, AuditEventType.EGRESS_ALLOWED) == []  # reads are not events
    # the admin of beta sees no row of alpha
    assert (await w.users["bob"].get("/egress/flows", headers=ns("beta"))).json() == []
    assert (await w.users["bob"].get("/egress/flows", headers=ns("alpha"))).status_code == 403
    await w.close()


# ---- resource requests ---------------------------------------------------------------------------


def blocked(host: str, count: int = 1, reason: str = "no_resource") -> dict:
    return {"type": "blocked", "at": time.time(), "host": host, "port": 443, "method": "GET",
            "path": "/", "reason": reason, "count": count}  # fmt: skip


def learned(host: str, count: int = 1) -> dict:
    return {"type": "learned", "at": time.time(), "host": host, "port": 443, "method": "GET",
            "path": "/", "count": count}  # fmt: skip


async def requests(w, who: str = "alice", space: str = "alpha") -> list[dict]:
    r = await w.users[who].get("/egress/requests", headers=ns(space))
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_refused_address_becomes_a_request_and_approval_makes_a_resource(
    make_app, session, tmp_path
):
    w, keys, _ = await gateway_world(session, make_app, tmp_path)
    await send(w, keys["alpha"], [blocked("api.example.org"), blocked("pypi.org", 3)])
    await send(w, keys["alpha"], [blocked("api.example.org", 4)])
    listed = {r["host"]: r for r in await requests(w)}
    assert {h: (r["state"], r["hits"], r["port"], r["template"]) for h, r in listed.items()} == {
        "api.example.org": ("pending", 5, 443, None),
        "pypi.org": ("pending", 3, 443, "pypi"),  # the hint: a template would open it
    }
    assert await requests(w, "bob", "beta") == []
    alice = w.users["alice"]
    made = await alice.post(
        f"/egress/requests/{listed['api.example.org']['id']}/approve", headers=ns("alpha"),
        json={"name": "example-api", "access": "read"},
    )  # fmt: skip
    assert made.status_code == 201, made.text
    assert (made.json()["name"], made.json()["hosts"], made.json()["access"]) == (
        "example-api", ["api.example.org"], "read",
    )  # fmt: skip
    after = {r["host"]: r for r in await requests(w)}
    assert (after["api.example.org"]["state"], after["api.example.org"]["resource"]) == (
        "approved", "example-api",
    )  # fmt: skip
    # the gateway gets the resource with its next settings
    names = [x["name"] for x in (await config(w, keys["alpha"])).json()["resources"]]
    assert names == ["crm", "example-api", "yorath"]
    approved = await audit_of(session, AuditEventType.EGRESS_REQUEST_APPROVED)
    assert [(e.details["host"], e.details["resource"], e.details["hits"]) for e in approved] == [
        ("api.example.org", "example-api", 5)
    ]
    again = await alice.post(
        f"/egress/requests/{listed['api.example.org']['id']}/approve", headers=ns("alpha"),
        json={"name": "twice", "access": "read"},
    )  # fmt: skip
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "conflict")
    await w.close()


@pytest.mark.covers("INV-EGR-2")
async def test_the_last_refusals_of_a_request_are_read_by_its_admin_only(
    make_app, session, tmp_path
):
    w, keys, tokens = await gateway_world(session, make_app, tmp_path)
    now = time.time()
    refused = {"type": "blocked", "host": "httpbin.org", "port": 80, "reason": "no_resource"}
    await send(w, keys["alpha"], [
        {**refused, "at": now - 60, "method": "GET", "path": f"/get?token={tokens['alpha']}"},
        {**refused, "at": now - 5, "method": "POST", "path": "/post",
         "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736", "authorization": tokens["alpha"]},
        {**refused, "at": now, "host": "example.org", "method": "GET", "path": "/other"},
        {**refused, "at": now, "port": 443, "method": "GET", "path": "/tls"},
    ])  # fmt: skip
    listed = {(r["host"], r["port"]): r["id"] for r in await requests(w)}
    assert sorted(listed) == [("example.org", 80), ("httpbin.org", 80), ("httpbin.org", 443)]
    path = f"/egress/requests/{listed['httpbin.org', 80]}/events"
    r = await w.users["alice"].get(path, headers=ns("alpha"))
    assert r.status_code == 200, r.text
    assert [(e["method"], e["path"], e["reason"], e["trace_id"]) for e in r.json()] == [
        ("POST", "/post", "no_resource", "4bf92f3577b34da6a3ce929d0e0e4736"),
        ("GET", "/get", "no_resource", None),
    ]
    assert sorted(r.json()[0]) == ["at", "method", "path", "reason", "trace_id"]
    assert tokens["alpha"] not in r.text
    # the request of alpha from beta is a missing one; an editor of alpha is not its admin
    other = await w.users["bob"].get(path, headers=ns("beta"))
    assert (other.status_code, other.json()["detail"]["code"]) == (404, "not_found")
    assert (await w.users["eve"].get(path, headers=ns("alpha"))).status_code == 403
    # no more than twenty, the newest first
    await send(w, keys["alpha"], [
        {**refused, "at": now - 4 + i / 10, "method": "GET", "path": f"/n{i}"} for i in range(25)
    ])  # fmt: skip
    many = (await w.users["alice"].get(path, headers=ns("alpha"))).json()
    assert [e["path"] for e in many][:3] == ["/n24", "/n23", "/n22"]
    assert len(many) == 20
    await w.close()


async def test_a_dismissed_address_stays_closed_and_asks_no_more(make_app, session, tmp_path):
    w, keys, _ = await gateway_world(session, make_app, tmp_path)
    await send(w, keys["alpha"], [blocked("tracker.example.net")])
    request_id = (await requests(w))[0]["id"]
    # the admin of another Namespace does not find it
    foreign = await w.users["bob"].post(
        f"/egress/requests/{request_id}/dismiss", headers=ns("beta")
    )
    assert (foreign.status_code, foreign.json()["detail"]["code"]) == (404, "not_found")
    assert (await requests(w))[0]["state"] == "pending"
    done = await w.users["alice"].post(
        f"/egress/requests/{request_id}/dismiss", headers=ns("alpha")
    )
    assert done.status_code == 204
    assert (await config(w, keys["alpha"])).json()["dismissed"] == [["tracker.example.net", 443]]
    await send(w, keys["alpha"], [blocked("tracker.example.net", 7, reason="dismissed")])
    assert [(r["state"], r["hits"]) for r in await requests(w)] == [("dismissed", 8)]
    dismissed = await audit_of(session, AuditEventType.EGRESS_REQUEST_DISMISSED)
    assert [e.details["host"] for e in dismissed] == ["tracker.example.net"]
    await w.close()


async def test_a_learned_address_is_recorded_once_and_counted(make_app, session, tmp_path):
    w, keys, _ = await gateway_world(session, make_app, tmp_path)
    assert (await set_mode(w.users["alice"], "alpha", "learn")).status_code == 200
    await send(w, keys["alpha"], [learned("api.example.org")])
    await send(w, keys["alpha"], [learned("api.example.org", 100)])  # the folded repeats
    assert [(r["host"], r["state"], r["hits"]) for r in await requests(w)] == [
        ("api.example.org", "learned", 101)
    ]
    events = await audit_of(session, AuditEventType.EGRESS_LEARNED)
    assert [(e.details["host"], e.details["count"]) for e in events] == [("api.example.org", 1)]
    # back in enforce the same address is refused and waits for the admin
    await send(w, keys["alpha"], [blocked("api.example.org")])
    assert [(r["state"], r["hits"]) for r in await requests(w)] == [("pending", 102)]
    await w.close()


async def test_cli_lists_approves_and_dismisses_requests(make_app, session, tmp_path, database_url):
    w, keys, _ = await gateway_world(session, make_app, tmp_path)
    await send(w, keys["alpha"], [blocked("pypi.org", 2), blocked("tracker.example.net")])
    await send(w, keys["alpha"], [{**blocked("db.example.org"), "port": 8443}])
    env = {
        **os.environ,
        "YORATH_DATABASE_URL": database_url,
        "YORATH_SECRET_KEY": w.app.state.settings.secret_key,
    }

    def cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "yorath.cli", "namespace", "egress", "request", *args, "-n", "alpha"],
            cwd=CORE, capture_output=True, text=True, env=env,
        )  # fmt: skip

    assert sorted(cli("list").stdout.splitlines()) == [
        "db.example.org:8443: pending, 1 calls",
        "pypi.org: pending, 2 calls, template pypi",
        "tracker.example.net: pending, 1 calls",
    ]
    made = cli("approve", "db.example.org:8443", "--name", "example-db", "--access", "read")
    assert made.stdout == "example-db: db.example.org:8443 (read; external_service)\n", made.stderr
    assert cli("dismiss", "tracker.example.net").stdout == (
        "tracker.example.net: dismissed, stays closed\n"
    )
    missing = cli("dismiss", "nope.example.org")
    assert (missing.returncode, missing.stderr) == (
        2, "error (not_found): no request for nope.example.org in alpha\n",
    )  # fmt: skip
    assert sorted(cli("list").stdout.splitlines()) == [
        "db.example.org:8443: approved → example-db, 1 calls",
        "pypi.org: pending, 2 calls, template pypi",
        "tracker.example.net: dismissed, 1 calls",
    ]
    await w.close()


# ---- the node service ----------------------------------------------------------------------------

CA = "-----BEGIN CERTIFICATE-----\nMIIBtest\n-----END CERTIFICATE-----\n"


async def node_world(session, make_app, tmp_path):
    """A gateway world whose main node exists and whose node service has a token."""
    from yorath.control.model import Cluster, Node

    w, keys, tokens = await gateway_world(
        session, lambda **kw: make_app(**kw, node_token="node-token-1"), tmp_path
    )
    cluster_id = await session.scalar(text("SELECT id FROM clusters LIMIT 1"))
    assert cluster_id is not None and Cluster is not None
    session.add(
        Node(
            cluster_id=cluster_id, name="local", role="main", status="active", cpu_count=4, ram_gb=8
        )
    )
    await session.commit()
    return w, keys, tokens


def node() -> dict[str, str]:
    return {"Authorization": "Bearer node-token-1"}


async def test_the_node_service_is_told_which_gateways_to_run_and_reports_them(
    make_app, session, tmp_path
):
    w, keys, _ = await node_world(session, make_app, tmp_path)
    alice, api = w.users["alice"], client(w.app)
    mail = await alice.post(
        "/egress/resources", headers=ns("alpha"),
        json={"name": "inbox", "kind": "external_service", "protocol": "imap", "access": "read",
              "hosts": ["mail.alpha.yorath.internal"], "upstream": "imap.example.com:993",
              "listen_port": 993, "secret": "mailbox-pw-55"},
    )  # fmt: skip
    assert mail.status_code == 201, mail.text
    assert (await set_mode(w.users["bob"], "beta", "off")).status_code == 200
    desired = (await api.get("/node/desired", headers=node())).json()["namespace_gateways"]
    assert desired == [
        {"namespace": "alpha", "key": keys["alpha"], "core_url": "http://core:8000",
         "mail": [{"port": 993, "upstream": "tls://imap.example.com:993"}],
         "aliases": ["mail.alpha.yorath.internal"]},
    ]  # fmt: skip
    assert "mailbox-pw-55" not in str(desired)  # no secret of a resource goes to the node service
    status = (await alice.get("/egress/status", headers=ns("alpha"))).json()
    assert (status["state"], status["ca_ready"], status["network"], status["proxy"]) == (
        "pending", False, "yorath_ns_alpha", "http://gateway:3128",
    )  # fmt: skip
    no_ca = await alice.get("/egress/ca", headers=ns("alpha"))
    assert (no_ca.status_code, no_ca.json()["detail"]["code"]) == (404, "ca_not_ready")

    report = {"namespace_gateways": [
        {"namespace": "alpha", "state": "running", "ca": CA},
        # a node that sent a key instead of a certificate: it is not stored
        {"namespace": "beta", "state": "running", "ca": "-----BEGIN PRIVATE KEY-----\nMIIE\n"},
    ]}  # fmt: skip
    assert (await api.post("/node/report", headers=node(), json=report)).status_code == 204
    status = (await alice.get("/egress/status", headers=ns("alpha"))).json()
    assert (status["state"], status["ca_ready"], status["mode"]) == ("running", True, "enforce")
    ca = await alice.get("/egress/ca", headers=ns("alpha"))
    assert (ca.status_code, ca.text) == (200, CA)
    assert (await w.users["bob"].get("/egress/status", headers=ns("beta"))).json()["state"] == "off"
    stored = (await session.execute(text("SELECT name, egress_ca FROM namespaces"))).all()
    assert "PRIVATE KEY" not in str(stored)
    # the certificate of alpha is not served to the admin of beta
    assert (await w.users["bob"].get("/egress/ca", headers=ns("beta"))).status_code == 404
    assert (await w.users["bob"].get("/egress/ca", headers=ns("alpha"))).status_code == 403
    # turned off: the node service is told nothing of it and the state is off
    assert (await set_mode(alice, "alpha", "off")).status_code == 200
    assert (await api.get("/node/desired", headers=node())).json()["namespace_gateways"] == []
    assert (await alice.get("/egress/status", headers=ns("alpha"))).json()["state"] == "off"
    await api.aclose()
    await w.close()
