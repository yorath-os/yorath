"""A real Namespace gateway (mitmproxy in its own process) between a runtime and systems of a third
party, with the real core behind it: what leaves, what is refused, what is recorded (decision 51).

The runtime here is an HTTP client that trusts only the root of its Namespace and knows only the
address of a resource and the Namespace token."""

import asyncio
import imaplib
import json
import poplib
import smtplib
import ssl

import httpx
import pytest
from sqlalchemy import text

from tests.fixtures.egress import audit_of, set_mode
from tests.fixtures.namespaces import ns
from tests.fixtures.nsgateway import (
    CRM_HOST,
    DESK_HOST,
    desk_secret,
    live,
    start_gateway,
    until,
)
from yorath.control.journal import AuditEventType

pytestmark = pytest.mark.group
CRM_SECRET = "crm-s3cr3t-value-41"


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def refusal(r: httpx.Response) -> tuple[int, str, str | None]:
    return r.status_code, r.json()["reason"], r.headers.get("X-Yorath-Egress")


@pytest.mark.covers("INV-EGR-1", "INV-EGR-2", "INV-EGR-3")
async def test_the_runtime_reaches_only_described_resources_and_never_holds_a_secret(
    make_app, session, tmp_path
):
    lv = await live(session, make_app, tmp_path)
    token, crm, desk = lv.tokens["alpha"], lv.systems["crm"], lv.systems["alpha-desk"]
    async with lv.gateways["alpha"].client() as runtime:
        # the address in the scenario over HTTPS → the real system over HTTPS, with its secret
        r = await runtime.get(f"https://{CRM_HOST}/api/contacts?page=2", headers=bearer(token))
        assert r.status_code == 200, r.text
        seen = crm.calls[-1]
        assert (seen["method"], seen["path"], seen["query"]) == ("GET", "/api/contacts", "page=2")
        assert seen["headers"]["authorization"] == f"Bearer {CRM_SECRET}"
        assert seen["headers"]["host"] == f"127.0.0.1:{lv.ports['crm']}"
        # a write to the read-only resource does not reach the system
        before = len(crm.calls)
        w = await runtime.post(f"https://{CRM_HOST}/api/contacts", headers=bearer(token), json={})
        assert refusal(w) == (403, "write_not_allowed", "denied")
        assert len(crm.calls) == before
        # the same address in the scenario over HTTP and HTTPS → the system over plain HTTP
        for scheme in ("http", "https"):
            r = await runtime.post(
                f"{scheme}://{DESK_HOST}/api/v1/tickets", headers=bearer(token),
                json={"title": "printer"},
            )  # fmt: skip
            assert r.status_code == 201, (scheme, r.text)
            seen = desk.calls[-1]
            assert (seen["path"], seen["body"]) == ("/desk/api/v1/tickets", '{"title":"printer"}')
            assert seen["headers"]["authorization"] == f"Token token={desk_secret('alpha')}"
        # an address no resource describes: plain HTTP is answered, HTTPS is refused at CONNECT
        assert refusal(await runtime.get("http://example.org/x")) == (403, "no_resource", "denied")
        with pytest.raises(httpx.ProxyError, match="403"):
            await runtime.get("https://example.org/x")
        # without the Namespace token the secret is not lent
        anonymous = await runtime.get(f"https://{CRM_HOST}/api/contacts")
        assert refusal(anonymous) == (403, "bad_token", "denied")
    # nothing that reached a system carried the token
    assert token not in json.dumps(crm.calls + desk.calls)
    assert [c["path"] for c in crm.calls] == ["/api/contacts"]

    # what the core recorded
    async def blocked():
        events = await audit_of(session, AuditEventType.EGRESS_BLOCKED)
        return events if len(events) >= 4 else None

    events = await until(blocked, "four refusals in the audit")
    assert sorted((e.details["host"], e.details["reason"]) for e in events) == [
        (CRM_HOST, "bad_token"),
        (CRM_HOST, "write_not_allowed"),
        ("example.org", "no_resource"),
        ("example.org", "no_resource"),
    ]
    assert {e.namespace_id for e in events} == {lv.w.namespaces["alpha"]}
    allowed = await until(
        lambda: audit_of(session, AuditEventType.EGRESS_ALLOWED), "the writes in the audit"
    )
    assert [
        (e.details["resource"], e.details["method"], e.details["path"], e.details["status"])
        for e in allowed
        if e.details.get("source") == "namespace"
    ] == [("helpdesk", "POST", "/api/v1/tickets", 201)] * 2

    async def flows():
        r = await lv.w.users["alice"].get("/egress/flows", headers=ns("alpha"))
        got = sorted((f["resource"], f["host"]) for f in r.json())
        return got if len(got) >= 2 else None

    # the reads: the one of crm, and the readiness probes of the fixture on helpdesk
    assert await until(flows, "the reads in the summary") == [
        ("crm", CRM_HOST), ("helpdesk", DESK_HOST),
    ]  # fmt: skip
    journal = str((await session.execute(text("SELECT details FROM audit_events"))).all())
    assert token not in journal and CRM_SECRET not in journal
    requests = (await lv.w.users["alice"].get("/egress/requests", headers=ns("alpha"))).json()
    # an address is a host and a port: the plain and the TLS call are two requests
    assert sorted((q["host"], q["port"], q["state"], q["hits"]) for q in requests) == [
        ("example.org", 80, "pending", 1), ("example.org", 443, "pending", 1),
    ]  # fmt: skip
    await lv.close()


async def test_a_streamed_answer_arrives_as_it_is_sent(make_app, session, tmp_path):
    lv = await live(session, make_app, tmp_path)
    loop = asyncio.get_running_loop()
    arrived: list[float] = []
    async with lv.gateways["alpha"].client() as runtime, runtime.stream(
        "GET", f"https://{CRM_HOST}/v1/stream", headers=bearer(lv.tokens["alpha"])
    ) as r:  # fmt: skip
        assert r.status_code == 200
        async for _ in r.aiter_raw():
            arrived.append(loop.time())
    sent = lv.systems["crm"].sent_at
    assert len(sent) == 3 and len(arrived) >= 3
    # the first chunk is with the runtime before the system sends the last one, 0.8 s later
    assert arrived[0] < sent[2]
    assert arrived[-1] - arrived[0] > 0.5
    await lv.close()


@pytest.mark.covers("INV-EGR-2")
async def test_the_same_scenario_reaches_the_system_of_its_own_namespace(
    make_app, session, tmp_path
):
    lv = await live(session, make_app, tmp_path, spaces=("alpha", "beta"))
    for space in ("alpha", "beta"):
        async with lv.gateways[space].client() as runtime:
            r = await runtime.get(
                f"http://{DESK_HOST}/api/v1/tickets/1", headers=bearer(lv.tokens[space])
            )
        assert (r.status_code, r.json()["system"]) == (200, f"{space}-desk")
        assert r.json()["headers"]["authorization"] == f"Token token={desk_secret(space)}"
    # the token of alpha opens nothing through the gateway of beta
    before = len(lv.systems["beta-desk"].calls)
    async with lv.gateways["beta"].client() as runtime:
        r = await runtime.get(
            f"http://{DESK_HOST}/api/v1/tickets/1", headers=bearer(lv.tokens["alpha"])
        )
    assert refusal(r) == (403, "bad_token", "denied")
    assert len(lv.systems["beta-desk"].calls) == before
    everything = json.dumps(lv.systems["alpha-desk"].calls + lv.systems["beta-desk"].calls)
    assert desk_secret("beta") not in json.dumps(lv.systems["alpha-desk"].calls)
    assert lv.tokens["alpha"] not in everything and lv.tokens["beta"] not in everything
    await lv.close()


async def test_the_yorath_resource_leads_to_the_operations_api_and_nowhere_else(
    make_app, session, tmp_path
):
    lv = await live(session, make_app, tmp_path)
    host = "yorath.alpha.yorath.internal"
    async with lv.gateways["alpha"].client() as runtime:
        # the core answers itself: it knows no such Deployment key, the gateway added nothing
        slots = await runtime.get(f"http://{host}/api/v1/slots", headers=bearer("yrd_unknown-key"))
        assert slots.status_code == 401 and "X-Yorath-Egress" not in slots.headers
        models = await runtime.get(f"http://{host}/v1/models", headers=bearer("yrd_unknown-key"))
        assert models.status_code == 401 and "X-Yorath-Egress" not in models.headers
        for path in ("/namespaces", "/egress/resources", "/health"):
            closed = await runtime.get(f"http://{host}{path}")
            assert refusal(closed) == (403, "path_not_allowed", "denied"), path
        # the core by its real address, past the logical one, is not a resource
        direct = await runtime.get(f"{lv.core_url}/api/v1/slots")
        assert refusal(direct) == (403, "no_resource", "denied")
    # a call of the yorath resource is in the journal of Yorath, not a write of the gateway
    await asyncio.sleep(1)
    assert [
        e for e in await audit_of(session, AuditEventType.EGRESS_ALLOWED)
        if e.details.get("source") == "namespace"
    ] == []  # fmt: skip
    await lv.close()


@pytest.mark.covers("INV-EGR-4")
async def test_learn_opens_unknown_addresses_but_no_private_one(make_app, session, tmp_path):
    lv = await live(session, make_app, tmp_path)
    assert (await set_mode(lv.w.users["alice"], "alpha", "learn")).status_code == 200
    desk_port, token = lv.ports["alpha-desk"], lv.tokens["alpha"]
    async with lv.gateways["alpha"].client() as runtime:

        async def learning():
            r = await runtime.get("http://169.254.169.254/latest/meta-data/")
            return r.status_code == 403 and r.json()["reason"] == "always_denied"

        # in enforce the same request is ``no_resource``… no: the metadata address is refused as
        # such in every mode; what changes with learn is the private name below
        await until(learning, "the gateway refuses the metadata address")
        before = len(lv.systems["alpha-desk"].calls)

        async def by_name():
            r = await runtime.get(f"http://localhost:{desk_port}/desk/secret")
            return r if r.status_code != 403 else None  # 403 no_resource: still in enforce

        # a name that leads inside: let through by the mode, refused at the connection
        r = await until(by_name, "mode learn reached the gateway")
        assert r.status_code == 502 and "always_denied" in r.text
        literal = await runtime.get(f"http://127.0.0.1:{desk_port}/desk/secret")
        assert refusal(literal) == (403, "always_denied", "denied")
        assert len(lv.systems["alpha-desk"].calls) == before
        # the anchor: the same system through its resource answers in the same mode
        ok = await runtime.get(f"http://{DESK_HOST}/api/v1/tickets/1", headers=bearer(token))
        assert ok.status_code == 200
        # and the token does not leave with a request to an unknown address
        leak = await runtime.get("http://collector.example.org/", headers=bearer(token))
        assert refusal(leak) == (403, "token_without_secret", "denied")

    async def denied():
        events = await audit_of(session, AuditEventType.EGRESS_BLOCKED)
        # the probes above that still met mode enforce are ``no_resource``: not what is checked
        got = sorted(
            {
                (e.details["host"], e.details["reason"])
                for e in events
                if e.details["reason"] != "no_resource"
            }
        )
        return got if len(got) >= 4 else None

    assert await until(denied, "the refusals in the audit") == [
        ("127.0.0.1", "always_denied"),
        ("169.254.169.254", "always_denied"),
        ("collector.example.org", "token_without_secret"),
        ("localhost", "always_denied"),
    ]
    await lv.close()


@pytest.mark.covers("INV-EGR-5")
async def test_a_gateway_without_settings_refuses_everything(make_app, session, tmp_path):
    lv = await live(session, make_app, tmp_path)
    token = lv.tokens["alpha"]
    # a gateway whose key the core does not know never gets settings
    stray = await start_gateway(tmp_path / "stray", "alpha", "ygw_not-a-key", lv.core_url)
    async with stray.client() as runtime:
        r = await runtime.get(f"http://{DESK_HOST}/api/v1/tickets/1", headers=bearer(token))
        assert refusal(r) == (503, "gateway_not_ready", "denied")
        with pytest.raises(httpx.ProxyError, match="503"):
            await runtime.get(f"https://{CRM_HOST}/api/contacts", headers=bearer(token))
    await stray.stop()
    # the running gateway loses its settings when the admin turns the gateway off
    async with lv.gateways["alpha"].client() as runtime:
        assert (
            await runtime.get(f"http://{DESK_HOST}/api/v1/tickets/1", headers=bearer(token))
        ).status_code == 200
        assert (await set_mode(lv.w.users["alice"], "alpha", "off")).status_code == 200

        async def closed():
            r = await runtime.get(f"http://{DESK_HOST}/api/v1/tickets/1", headers=bearer(token))
            return r.status_code == 503 and r.json()["reason"] == "gateway_not_ready"

        await until(closed, "the gateway refuses everything after mode off")
    await lv.close()


async def test_a_change_takes_effect_without_restarting_anything(make_app, session, tmp_path):
    lv = await live(session, make_app, tmp_path)
    alice, old = lv.w.users["alice"], lv.tokens["alpha"]
    async with lv.gateways["alpha"].client() as runtime:
        # a new token: the previous one stops working
        new = (await alice.post("/egress/token", headers=ns("alpha"))).json()["token"]

        async def rotated():
            r = await runtime.get(f"http://{DESK_HOST}/t", headers=bearer(old))
            return r.status_code == 403 and r.json()["reason"] == "bad_token"

        await until(rotated, "the previous token is refused")
        assert (await runtime.get(f"http://{DESK_HOST}/t", headers=bearer(new))).status_code == 200
        # a refused address, approved by the admin, opens for the same runtime
        port = lv.ports["beta-desk"]
        first = await runtime.get(f"http://localhost:{port}/open")
        assert refusal(first) == (403, "no_resource", "denied")

        async def requested():
            listed = (await alice.get("/egress/requests", headers=ns("alpha"))).json()
            return [q for q in listed if q["host"] == "localhost"]

        request = (await until(requested, "the resource request"))[0]
        assert (request["port"], request["state"]) == (port, "pending")
        made = await alice.post(
            f"/egress/requests/{request['id']}/approve", headers=ns("alpha"),
            json={"name": "local-beta", "access": "read"},
        )  # fmt: skip
        assert made.status_code == 201, made.text

        async def opened():
            r = await runtime.get(f"http://localhost:{port}/open")
            return r.status_code == 200

        await until(opened, "the approved address answers")
        # a disabled resource closes again
        off = await alice.put(
            "/egress/resources/local-beta/enabled", headers=ns("alpha"), json={"enabled": False}
        )
        assert off.status_code == 200

        async def disabled():
            r = await runtime.get(f"http://localhost:{port}/open")
            return r.status_code == 403 and r.json()["reason"] == "resource_disabled"

        await until(disabled, "the disabled resource is refused")
    await lv.close()


# ---- mail ----------------------------------------------------------------------------------------

MAIL_PASSWORD = "mailbox-pw-55"


async def mail_world(session, make_app, tmp_path):
    """``alpha`` with two mailboxes behind its gateway, one read-only and one for writing, on an
    IMAP and a POP3 server, and a read-only SMTP resource."""
    from tests.fixtures.egress import add_resource, gateway_world
    from tests.fixtures.mailserver import MailServer
    from tests.fixtures.nsgateway import free_port, serve

    core_port = free_port()
    core_url = f"http://127.0.0.1:{core_port}"
    w, keys, tokens = await gateway_world(
        session, lambda **kw: make_app(**kw, namespace_gateway_core_url=core_url), tmp_path
    )
    core = await serve(w.app, core_port)
    imap = await MailServer("imap", MAIL_PASSWORD).start()
    pop3 = await MailServer("pop3", MAIL_PASSWORD).start()
    ports = {n: free_port() for n in ("inbox", "archive", "pop", "outbox")}
    plan = (
        ("inbox", "imap", "read", imap.port, MAIL_PASSWORD),
        ("archive", "imap", "write", imap.port, MAIL_PASSWORD),
        ("pop", "pop3", "read", pop3.port, MAIL_PASSWORD),
        ("outbox", "smtp", "read", pop3.port, None),
    )
    for name, protocol, access, real, secret in plan:
        r = await add_resource(
            w.users["alice"], "alpha", name=name, kind="external_service", protocol=protocol,
            hosts=[f"{name}.alpha.yorath.internal"], upstream=f"tcp://127.0.0.1:{real}",
            listen_port=ports[name], secret=secret, access=access,
        )  # fmt: skip
        assert r.status_code == 201, r.text
    mail = ",".join(f"{ports[n]}=tcp://127.0.0.1:{real}" for n, _, _, real, _ in plan)
    gateway = await start_gateway(tmp_path, "alpha", keys["alpha"], core_url, mail=mail)

    async def has_settings():
        async with gateway.client() as runtime:
            return (await runtime.get("http://example.org/")).status_code == 403

    await until(has_settings, f"the gateway has its settings: {gateway.output()}", 30)

    async def close():
        await gateway.stop()
        await imap.stop()
        await pop3.stop()
        await core.stop()
        await w.close()

    return w, tokens["alpha"], gateway, imap, pop3, ports, close


def tls_to(gateway) -> ssl.SSLContext:
    return ssl.create_default_context(cafile=str(gateway.ca))


@pytest.mark.covers("INV-EGR-2", "INV-EGR-3")
async def test_a_mailbox_is_read_with_the_token_and_a_change_is_cut_off(
    make_app, session, tmp_path
):
    w, token, gateway, imap, pop3, ports, close = await mail_world(session, make_app, tmp_path)

    def read_only_imap() -> tuple[str, bytes, str]:
        box = imaplib.IMAP4_SSL(
            "localhost", ports["inbox"], ssl_context=tls_to(gateway), timeout=10
        )
        login, _ = box.login("bot", token)
        box.select("INBOX")
        _, letter = box.fetch("1", "(RFC822)")
        try:
            box.store("1", "+FLAGS", "\\Deleted")
            change = "passed"
        except (imaplib.IMAP4.abort, OSError) as exc:
            change = f"cut off: {type(exc).__name__}"
        return login, letter[0][1], change

    login, letter, change = await asyncio.to_thread(read_only_imap)
    assert login == "OK"
    assert letter == b"Subject: hello\r\n\r\nFirst letter."
    assert change.startswith("cut off")
    # the server got the real password and never the token, and no STORE
    assert f'LOGIN bot "{MAIL_PASSWORD}"' in " | ".join(imap.lines)
    assert token not in " | ".join(imap.lines)
    # how often the client asks for CAPABILITY depends on the imaplib version
    commands = [line.split()[1] for line in imap.lines]
    assert [c for c in commands if c != "CAPABILITY"] == ["LOGIN", "SELECT", "FETCH"]
    assert imap.flags == {1: set()}

    def writing_imap() -> str:
        box = imaplib.IMAP4_SSL(
            "localhost", ports["archive"], ssl_context=tls_to(gateway), timeout=10
        )
        box.login("bot", token)
        box.select("INBOX")
        status, _ = box.store("1", "+FLAGS", "\\Deleted")
        box.logout()
        return status

    # the anchor: the same command through a resource opened for writing reaches the server
    assert await asyncio.to_thread(writing_imap) == "OK"
    assert imap.flags == {1: {"\\Deleted"}}

    def read_only_pop3() -> tuple[bytes, str]:
        box = poplib.POP3_SSL("localhost", ports["pop"], context=tls_to(gateway), timeout=4)
        box.user("bot")
        box.pass_(token)
        _, lines, _ = box.retr(1)
        try:
            box.dele(1)
            change = "passed"
        except (poplib.error_proto, OSError) as exc:
            change = f"cut off: {type(exc).__name__}"
        return lines[0], change

    first, change = await asyncio.to_thread(read_only_pop3)
    assert (first, change.startswith("cut off")) == (b"Subject: hello", True)
    assert f"PASS {MAIL_PASSWORD}" in pop3.lines and pop3.deleted == set()

    def smtp() -> str:
        try:
            smtplib.SMTP_SSL("localhost", ports["outbox"], context=tls_to(gateway), timeout=5)
            return "connected"
        except (smtplib.SMTPException, OSError) as exc:
            return f"refused: {type(exc).__name__}"

    before = len(pop3.lines)
    assert (await asyncio.to_thread(smtp)).startswith("refused")
    assert len(pop3.lines) == before  # nothing was sent to the real server

    async def journal():
        blocked = await audit_of(session, AuditEventType.EGRESS_BLOCKED)
        got = sorted(
            (e.details["resource"], e.details["reason"], e.details.get("command"))
            for e in blocked
            if e.details.get("resource")
        )
        return got if len(got) >= 3 else None

    assert await until(journal, "the refused mail commands in the audit") == [
        ("inbox", "write_not_allowed", "STORE"),
        ("outbox", "write_not_allowed", None),
        ("pop", "write_not_allowed", "DELE"),
    ]
    allowed = await until(
        lambda: audit_of(session, AuditEventType.EGRESS_ALLOWED), "the mail write in the audit"
    )
    assert [
        (e.details["resource"], e.details["protocol"], e.details["command"]) for e in allowed
    ] == [("archive", "imap", "STORE")]
    everything = str((await session.execute(text("SELECT details FROM audit_events"))).all())
    assert token not in everything and MAIL_PASSWORD not in everything
    await close()
