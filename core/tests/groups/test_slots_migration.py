"""Migration 0009 on a filled installation: the model chosen for an agent becomes the binding of its
``model`` slot, a connected agent's Deployment stays live, the others wait for the update step.

Its own module: the test moves the schema down and up (R2).
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.fixtures.world import register_model, seed_demo
from yorath.control.model import DataClass, ModelProvider

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]


async def migrate(database_url: str, operation: str, revision: str) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", operation, revision, cwd=CORE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "YORATH_DATABASE_URL": database_url},
    )  # fmt: skip
    output, _ = await process.communicate()
    assert process.returncode == 0, output.decode()


async def test_chosen_model_becomes_the_model_slot_binding(
    make_app, session, tmp_path, database_url
):
    api, app = await seed_demo(session, make_app, tmp_path)
    await register_model(
        session, "openrouter/default", ModelProvider.OPENROUTER, "openai/x",
        [DataClass.PUBLIC, DataClass.INTERNAL],
    )  # fmt: skip
    await session.commit()
    await migrate(database_url, "downgrade", "0008_namespaces")
    try:
        # the previous version: hermes connected and on OpenRouter, research-agent switched too
        await session.execute(
            text(
                "INSERT INTO deployments (id, namespace_id, agent_revision_id, cluster_id, "
                "desired_instances, enabled) SELECT gen_random_uuid(), "
                "'019ac000-0000-7000-8000-000000000001', r.id, (SELECT id FROM clusters LIMIT 1), "
                "1, true FROM agent_revisions r JOIN agents a ON a.id = r.agent_id "
                "WHERE a.name = 'hermes'"
            )
        )
        chosen = {"hermes": "openrouter/default", "research-agent": "openrouter/default"}
        await session.execute(
            text(
                "INSERT INTO system_settings (key, value, updated_at) "
                "VALUES ('agent_models', CAST(:v AS jsonb), now()) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ),
            {"v": json.dumps(chosen)},
        )
        await session.commit()
    finally:
        await session.rollback()
        await migrate(database_url, "upgrade", "head")

    rows = (
        await session.execute(
            text(
                "SELECT a.name, d.status, d.revision_policy, m.name FROM deployments d "
                "JOIN agents a ON a.id = d.agent_id "
                "LEFT JOIN deployment_bindings b ON b.deployment_id = d.id AND b.slot = 'model' "
                "LEFT JOIN model_resources m ON m.id = b.resource_id ORDER BY a.name"
            )
        )
    ).all()
    assert [tuple(r) for r in rows] == [
        ("developer-agent", "draft", "latest", None),
        ("document-assistant", "draft", "latest", None),
        ("hermes", "active", "latest", "openrouter/default"),
        ("model-api", "draft", "latest", None),
        ("research-agent", "draft", "latest", "openrouter/default"),
    ]
    assert (
        await session.scalar(
            text("SELECT count(*) FROM system_settings WHERE key = 'agent_models'")
        )
        == 0
    )

    await session.commit()
    await migrate(database_url, "downgrade", "0008_namespaces")
    try:
        back = await session.scalar(
            text("SELECT value FROM system_settings WHERE key = 'agent_models'")
        )
        assert back == {"hermes": "openrouter/default", "research-agent": "openrouter/default"}
        # (developer-agent is not bound any more: the update step fills it in from the file)
        enabled = await session.scalar(text("SELECT bool_and(enabled) FROM deployments"))
        assert enabled is True
        await session.commit()
    finally:
        await session.rollback()
        await migrate(database_url, "upgrade", "head")
    await api.aclose()
