"""The Zammad connector of the distribution against a fake Zammad REST API (a third party): the
owner registers it as an external Tool Provider without changing the core; a Connection keeps it to
one queue; a note is internal and stays in the source ticket."""

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.fixtures.catalog import audit_of
from tests.fixtures.deployment_api import QUESTION, TICKET, build_api_world
from tests.fixtures.namespaces import ns
from tests.fixtures.zammad import CONFIG_SCHEMA, ZAMMAD_URL, Connector, FakeZammad
from yorath.control.journal import AuditEventType

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]
THREAD = "/api/v1/slots/conversation/read_thread"
NOTE = "/api/v1/slots/conversation/create_internal_note"


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)


@pytest.fixture
async def w(make_app, session, tmp_path, backends):
    world = await build_api_world(session, make_app, tmp_path, backends)
    yield world
    await world.close()
    assert world.zammad.unexpected == []


def _connection_headers(token: str | None, config: dict | None) -> dict[str, str]:
    out = {}
    if token is not None:
        out["Authorization"] = f"Bearer {token}"
    if config is not None:
        out["X-Yorath-Connection-Config"] = base64.b64encode(json.dumps(config).encode()).decode()
    return out


async def _direct(connector: Connector, tool: str, args: dict, headers: dict[str, str]):
    """A call to the connector as the Gateway makes it: Streamable HTTP with the Connection in the
    headers."""
    from yorath.control.tools.remote import default_http, remote_client

    async with default_http(headers) as http, remote_client(connector.url, http) as client:
        return await client.call_tool(tool, args)


# ---- registration ----------------------------------------------------------------------------


async def test_owner_registers_the_connector_with_the_cli(
    make_app, session, tmp_path, database_url
):
    """``yorath tool add`` and ``confirm``: two operations with their effect and contract version,
    and nothing of the core rebuilt (the core lists what the running connector says)."""
    from tests.fixtures.namespaces import build

    w = await build(session, make_app, tmp_path)
    connector = Connector(FakeZammad()).start()
    env = {**os.environ, "YORATH_DATABASE_URL": database_url, "NO_PROXY": "127.0.0.1",
           "YORATH_SECRET_KEY": w.app.state.settings.secret_key}  # fmt: skip

    def cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "yorath.cli", *args], cwd=CORE, capture_output=True, text=True,
            env=env,
        )  # fmt: skip

    try:
        schema = CORE.parent / "connectors" / "zammad" / "config-schema.json"
        assert json.loads(schema.read_text()) == CONFIG_SCHEMA  # the file the docs point to
        added = cli("tool", "add", "zammad", connector.url, "--requires-connection",
                    "--config-schema", str(schema))  # fmt: skip
        assert added.returncode == 0, added.stderr
        lines = added.stdout.splitlines()
        assert lines[0] == f"zammad: external, enabled, {connector.url}, 0.1.0"
        ops_lines = [line for line in lines if line.startswith("  zammad.")]
        assert [line.split(", contract ")[0] for line in ops_lines] == [
            "  zammad.create_internal_note: pending, effect write",
            "  zammad.read_thread: pending, effect read",
        ]
        for op, effect in (("read_thread", "read"), ("create_internal_note", "write")):
            ok = cli("tool", "confirm", "zammad", op, "--effect", effect)
            assert ok.returncode == 0, ok.stderr
        listed = {p["name"]: p for p in (await w.owner.get("/tools")).json()}
        ops = {o["name"]: o for o in listed["zammad"]["operations"]}
        assert {
            n: (o["effect"], o["state"], len(o["contract_version"])) for n, o in ops.items()
        } == {
            "read_thread": ("read", "confirmed", 64),
            "create_internal_note": ("write", "confirmed", 64),
        }
        assert listed["zammad"]["requires_connection"] is True
    finally:
        connector.stop()
        await w.close()


async def test_only_drafts_no_operation_answers_the_customer(w):
    r = await w.admin("alpha").get("/tools", headers=ns("alpha"))
    zammad = next(p for p in r.json() if p["name"] == "zammad")
    assert sorted((o["name"], o["effect"]) for o in zammad["operations"]) == [
        ("create_internal_note", "write"), ("read_thread", "read"),
    ]  # fmt: skip
    assert all(o["effect"] != "send" for o in zammad["operations"])


# ---- a Connection is one queue ---------------------------------------------------------------


async def test_each_namespace_reads_its_ticket_and_writes_one_internal_note(w):
    for space in ("alpha", "beta"):
        caller = w.workflow(space)
        thread = await caller.post(THREAD, json={"ticket_id": TICKET[space]})
        assert thread.status_code == 200, thread.text
        structured = thread.json()["result"]["structured"]
        assert (structured["ticket_id"], structured["title"]) == (
            TICKET[space],
            f"Question of {space}",
        )
        assert [a["body"] for a in structured["articles"]] == [QUESTION]
        assert thread.json()["data_class"] == "confidential"  # the class of the Connection
        note = await caller.post(
            NOTE, json={"ticket_id": TICKET[space], "body": f"Draft for {space}"},
            headers={"Idempotency-Key": f"n-{space}"},
        )  # fmt: skip
        assert note.status_code == 200, note.text
        assert [n["body"] for n in w.zammad.notes(TICKET[space])] == [f"Draft for {space}"]
        assert (
            note.json()["result"]["structured"]["article_id"]
            == w.zammad.notes(TICKET[space])[0]["id"]
        )


@pytest.mark.covers("INV-ZAM-1")
async def test_ticket_of_another_queue_is_not_found_and_gets_no_note(w, session):
    beta = w.workflow("beta")
    # beta's Zammad token reads every group: only the connector keeps it to Beta
    thread = await beta.post(THREAD, json={"ticket_id": TICKET["alpha"]})
    missing = await beta.post(THREAD, json={"ticket_id": 999})
    assert (thread.status_code, thread.json()["code"]) == (404, "not_found")
    assert {k: v for k, v in thread.json().items() if k not in ("execution_id", "detail")} == {
        k: v for k, v in missing.json().items() if k not in ("execution_id", "detail")
    }
    assert QUESTION not in thread.text and "Question of alpha" not in thread.text
    note = await beta.post(
        NOTE,
        json={"ticket_id": TICKET["alpha"], "body": "hijack"},
        headers={"Idempotency-Key": "h1"},
    )
    assert (note.status_code, note.json()["code"]) == (404, "not_found")
    assert w.zammad.notes(TICKET["alpha"]) == []
    assert [r for r in w.zammad.requests if r[0] == "POST"] == []
    called = await audit_of(session, AuditEventType.TOOL_CALLED)
    beta_calls = [e for e in called if e.namespace_id == w.ns.namespaces["beta"]]
    assert [(e.details["connection"], e.details["code"]) for e in beta_calls][-2:] == [
        ("beta-queue", "not_found"), ("beta-queue", "not_found"),
    ]  # fmt: skip
    # anchor: the alpha queue reads that same ticket
    assert (
        await w.workflow("alpha").post(THREAD, json={"ticket_id": TICKET["alpha"]})
    ).status_code == 200


async def test_note_is_internal_in_the_source_ticket(w):
    r = await w.workflow("alpha").post(
        NOTE, json={"ticket_id": TICKET["alpha"], "body": "Draft: one hour, see the contract."},
        headers={"Idempotency-Key": "draft-1"},
    )  # fmt: skip
    assert r.status_code == 200
    articles = w.zammad.articles[TICKET["alpha"]]
    assert [(a["type"], a["internal"], a["sender"]) for a in articles] == [
        ("email", False, "Customer"), ("note", True, "Agent"),
    ]  # fmt: skip
    assert w.zammad.requests[-1] == (
        "POST", "/api/v1/ticket_articles",
        {"ticket_id": 1, "body": "Draft: one hour, see the contract.", "content_type": "text/plain",
         "type": "note", "internal": True},
    )  # fmt: skip


# ---- the connector itself --------------------------------------------------------------------


async def test_connector_refuses_a_call_without_its_connection():
    zammad = FakeZammad(tokens={"t": {"Alpha"}})
    zammad.ticket(1, "Alpha", "T", QUESTION)
    connector = Connector(zammad).start()
    config = {"url": ZAMMAD_URL, "group": "Alpha"}
    try:
        cases = [
            (_connection_headers(None, config), "tool_error", "the connection has no Zammad token"),
            (_connection_headers("t", None), "tool_error", "the connection settings are missing or unreadable"),
            (_connection_headers("t", {"url": ZAMMAD_URL}), "tool_error", "the connection needs url and group"),
            (_connection_headers("wrong", config), "tool_error", "Zammad refused the token of the connection"),
        ]  # fmt: skip
        for headers, code, message in cases:
            raw = await _direct(connector, "read_thread", {"ticket_id": 1}, headers)
            assert (raw.is_error, raw.structured_content) == (
                True,
                {"code": code, "message": message},
            )
        empty = await _direct(connector, "create_internal_note", {"ticket_id": 1, "body": " "},
                              _connection_headers("t", config))  # fmt: skip
        assert empty.structured_content["code"] == "invalid_arguments"
        ok = await _direct(
            connector, "read_thread", {"ticket_id": 1}, _connection_headers("t", config)
        )
        assert ok.is_error is False and ok.structured_content["articles"][0]["body"] == QUESTION
        assert zammad.notes(1) == []
    finally:
        connector.stop()
    assert zammad.unexpected == []


async def test_connector_declares_its_schemas():
    connector = Connector(FakeZammad()).start()
    try:
        from yorath.control.tools.remote import default_http, list_remote

        listing = await list_remote(connector.url, default_http)
    finally:
        connector.stop()
    tools = {t.name: t for t in listing.tools}
    assert (listing.server_name, listing.server_version) == ("yorath-zammad", "0.1.0")
    assert tools["read_thread"].input_schema["required"] == ["ticket_id"]
    assert tools["create_internal_note"].input_schema["required"] == ["ticket_id", "body"]
    assert sorted(tools["create_internal_note"].output_schema["required"]) == [
        "article_id",
        "internal",
        "ticket_id",
    ]
    assert sorted(tools["read_thread"].output_schema["properties"]) == [
        "articles",
        "number",
        "ticket_id",
        "title",
    ]
    assert tools["read_thread"].annotations["readOnlyHint"] is True
    assert tools["create_internal_note"].annotations["readOnlyHint"] is False
