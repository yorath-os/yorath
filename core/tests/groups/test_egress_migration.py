"""Migration 0012 on a filled installation: every Namespace gets the gateway mode ``off``, the
egress tables come empty, and the way back leaves the previous schema.

Its own module: the test moves the schema down and up (R2).
"""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.fixtures.corpus import OWNER
from yorath.control.model import Access, EgressResource, ResourceGroup

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]
TABLES = "SELECT count(*) FROM information_schema.tables WHERE table_name IN ('egress_resources', 'egress_requests')"
COLUMNS = (
    "SELECT column_name FROM information_schema.columns WHERE table_name = :t "
    "AND (column_name LIKE 'egress_%' OR column_name IN ('namespace_id', 'resource')) "
    "ORDER BY column_name"
)


async def migrate(database_url: str, operation: str, revision: str) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "alembic", operation, revision, cwd=CORE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "YORATH_DATABASE_URL": database_url},
    )  # fmt: skip
    output, _ = await process.communicate()
    assert process.returncode == 0, output.decode()


async def columns(session, table: str) -> list[str]:
    return list((await session.scalars(text(COLUMNS), {"t": table})).all())


async def test_upgrade_gives_every_namespace_mode_off_and_downgrade_restores(
    make_app, session, api, database_url
):
    assert (await api.post("/auth/setup", json=OWNER)).status_code == 201
    assert (await api.post("/namespaces", json={"name": "alpha"})).status_code == 201
    await session.commit()
    await migrate(database_url, "downgrade", "0011_deployment_api")
    try:
        assert await session.scalar(text(TABLES)) == 0
        assert await columns(session, "namespaces") == []
        assert await columns(session, "egress_flows") == []
        names = (await session.scalars(text("SELECT name FROM namespaces ORDER BY name"))).all()
        assert list(names) == ["alpha", "default"]  # the data of the previous version is intact
        await session.commit()
    finally:
        await session.rollback()
        await migrate(database_url, "upgrade", "head")
    modes = (
        await session.execute(text("SELECT name, egress_mode FROM namespaces ORDER BY name"))
    ).all()
    assert [tuple(r) for r in modes] == [("alpha", "off"), ("default", "off")]
    assert await session.scalar(text("SELECT count(*) FROM egress_resources")) == 0
    assert await session.scalar(text("SELECT count(*) FROM egress_requests")) == 0
    assert await columns(session, "namespaces") == [
        "egress_ca",
        "egress_key_hash",
        "egress_mode",
        "egress_reported_at",
        "egress_state",
        "egress_token_hash",
    ]
    assert await columns(session, "egress_flows") == ["namespace_id", "resource"]


async def test_a_resource_without_a_namespace_is_refused_by_the_database(session):
    session.add(
        EgressResource(
            name="crm",
            kind=ResourceGroup.EXTERNAL_SERVICE,
            hosts=["crm.example.com"],
            access=Access.READ,
        )  # fmt: skip
    )
    with pytest.raises(IntegrityError, match="namespace_id"):
        await session.flush()
    await session.rollback()
