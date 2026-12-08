"""Migration 0010 on a filled installation: a tool slot bound to a registry name becomes a binding
of the catalog operation ``yorath.<name>``, and back.

Its own module: the test moves the schema down and up (R2).
"""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.fixtures.world import seed_demo

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]
BINDINGS = (
    "SELECT a.name, b.slot, b.resource_kind, b.resource_name, o.name FROM deployment_bindings b "
    "JOIN deployments d ON d.id = b.deployment_id JOIN agents a ON a.id = d.agent_id "
    "{join} WHERE b.slot IN ('web', 'github') ORDER BY a.name"
)


async def migrate(database_url: str, operation: str, revision: str) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", operation, revision, cwd=CORE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "YORATH_DATABASE_URL": database_url},
    )  # fmt: skip
    output, _ = await process.communicate()
    assert process.returncode == 0, output.decode()


async def test_tool_bindings_become_catalog_operations(make_app, session, tmp_path, database_url):
    api, app = await seed_demo(session, make_app, tmp_path)
    with_ops = BINDINGS.format(join="LEFT JOIN operations o ON o.id = b.resource_id")
    before = [tuple(r) for r in (await session.execute(text(with_ops))).all()]
    assert before == [
        ("developer-agent", "github", "operation", None, "github"),
        ("research-agent", "web", "operation", None, "web_search"),
    ]
    await session.commit()
    await migrate(database_url, "downgrade", "0009_agent_slots")
    try:
        old = BINDINGS.format(join="LEFT JOIN (SELECT NULL::uuid AS id, NULL AS name) o ON false")
        rows = [tuple(r) for r in (await session.execute(text(old))).all()]
        assert rows == [
            ("developer-agent", "github", "tool", "github", None),
            ("research-agent", "web", "tool", "web_search", None),
        ]
        await session.commit()
    finally:
        await session.rollback()
        await migrate(database_url, "upgrade", "head")
    after = [tuple(r) for r in (await session.execute(text(with_ops))).all()]
    assert after == before  # the same operations, by their new ids
    builtin = await session.scalar(
        text("SELECT count(*) FROM operations o JOIN tool_providers p ON p.id = o.provider_id "
             "WHERE p.name = 'yorath' AND o.state = 'confirmed'")
    )  # fmt: skip
    assert builtin == 6
    await api.aclose()
