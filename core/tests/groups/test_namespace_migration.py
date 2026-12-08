"""Migration 0008 on a filled installation: everything goes to ``default`` and keeps working.

Its own module: the test moves the schema down and up (R2).
"""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.fixtures.corpus import AGENTS_DIR
from tests.fixtures.world import ask, event, seed_chat
from yorath.control.agents.loader import sync_agents_dir
from yorath.control.model import DEFAULT_NAMESPACE_ID
from yorath.enforcement.policy_store import sync_default_policies

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]
SCOPED = (
    "data_assets",
    "deployments",
    "executions",
    "policies",
    "api_keys",
    "audit_events",
    "trace_spans",
    "conversations",
)


async def migrate(database_url: str, operation: str, revision: str) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", operation, revision, cwd=CORE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "YORATH_DATABASE_URL": database_url},
    )  # fmt: skip
    output, _ = await process.communicate()
    assert process.returncode == 0, output.decode()


async def counts(session) -> dict[str, int]:
    return {t: await session.scalar(text(f"select count(*) from {t}")) for t in SCOPED}


async def test_update_puts_everything_in_default_and_chat_answers(
    make_app, session, tmp_path, database_url
):
    api, app = await seed_chat(session, make_app, tmp_path)
    await sync_default_policies(session, DEFAULT_NAMESPACE_ID)  # bootstrap does it on install
    await api.post(
        "/users", json={"login": "anna", "password": "anna-pass-1", "display_name": "Anna"}
    )
    assert (await api.post("/api-keys", json={"name": "hermes"})).status_code == 201
    conv = (await api.post("/chat/conversations", json={})).json()
    question = "How many vacation days can I carry over?"
    before = event(await ask(api, conv["id"], question), "done")["text"]
    assert "56" in before
    rows = await counts(session)
    assert all(rows[t] > 0 for t in SCOPED), rows
    await session.commit()  # no open transaction may hold the tables the migration alters

    await migrate(database_url, "downgrade", "0007_current_node_name")
    try:
        assert await session.scalar(text("select to_regclass('namespaces')")) is None
        assert await counts(session) == rows  # the downgrade keeps every row
    finally:
        await session.rollback()
        await migrate(database_url, "upgrade", "head")

    for table in SCOPED:
        others = await session.scalar(
            text(f"select count(*) from {table} where namespace_id <> :ns"),
            {"ns": DEFAULT_NAMESPACE_ID},
        )
        assert others == 0, table
    assert await counts(session) == rows
    models = await session.scalar(text("select count(*) from model_resources"))
    granted = await session.scalar(
        text(
            "select count(*) from resource_grants where resource_kind = 'model_resource' "
            "and to_namespace_id = :ns and operations = array['invoke']::varchar[]"
        ),
        {"ns": DEFAULT_NAMESPACE_ID},
    )
    assert models == 2 and granted == models
    members = (await session.execute(text("select u.login, m.roles from namespace_members m "
                                          "join users u on u.principal_id = m.user_id"))).all()  # fmt: skip
    assert [(login, list(roles)) for login, roles in members] == [("anna", [])]
    # the update step after the migrations (yorath bootstrap): the built-in Deployments of default
    # get their bindings from agents/deployments.yaml again
    await sync_agents_dir(session, AGENTS_DIR)
    after = event(await ask(api, conv["id"], question), "done")["text"]
    assert after == before
    await api.aclose()
