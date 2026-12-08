"""``yorath tool …`` and ``yorath connection …`` in the core container: the same operations as the
``/tools`` and ``/connections`` API, on behalf of the first owner.

``tool add`` reads ``tools/list`` of the server and prints every operation with its description and
the suggested kind of effect: nothing is callable until ``tool confirm``. A Connection's secret is
read from stdin (``--secret-stdin``), never from the command line.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.connections import service as connections
from yorath.control.model import (
    DEFAULT_NAMESPACE,
    Connection,
    DataClass,
    Effect,
    Namespace,
    Operation,
    ToolProvider,
    User,
)
from yorath.control.tools import catalog
from yorath.control.tools.remote import default_http
from yorath.db import make_engine, make_sessions
from yorath.enforcement.secrets import DbSecretStore
from yorath.settings import get_settings


def add_parser(sub: argparse._SubParsersAction) -> None:
    tp = sub.add_parser("tool", help="tool catalog: MCP servers and their operations (owner)")
    t = tp.add_subparsers(dest="tool_cmd", required=True)
    add = t.add_parser("add", help="register an external MCP server (Streamable HTTP)")
    add.add_argument("name", help="provider name: lower case letters, digits and _")
    add.add_argument("url", help="the MCP endpoint, e.g. https://mcp.example/mcp")
    add.add_argument(
        "--requires-connection", action="store_true",
        help="every call needs a Connection of the Namespace (a mailbox, a queue)",
    )  # fmt: skip
    add.add_argument("--config-schema", type=Path, help="JSON Schema file of Connection settings")
    t.add_parser("list", help="providers and operations with their state")
    for name, text in (
        ("refresh", "compare the operations with tools/list of the server now"),
        ("disable", "stop the next call of a provider or one operation in every Namespace"),
        ("enable", "allow the calls again"),
    ):
        p = t.add_parser(name, help=text)
        p.add_argument("provider")
        if name != "refresh":
            p.add_argument("operation", nargs="?", help="one operation (default: the provider)")
    cf = t.add_parser("confirm", help="accept the description, schemas and effect of an operation")
    cf.add_argument("provider")
    cf.add_argument("operation")
    cf.add_argument("--effect", required=True, choices=[e.value for e in Effect])

    cp = sub.add_parser("connection", help="Connections of a Namespace to a provider (admin)")
    c = cp.add_subparsers(dest="connection_cmd", required=True)
    ca = c.add_parser("add", help="a Connection: settings, secret, allowed operations")
    ca.add_argument("name")
    ca.add_argument("--provider", required=True)
    ca.add_argument("--namespace", "-n", default=DEFAULT_NAMESPACE)
    ca.add_argument("--config", default="{}", help="settings as JSON (no secret here)")
    ca.add_argument("--allow", default="", help="allowed operations, comma separated")
    ca.add_argument("--secret-stdin", action="store_true", help="read the secret from stdin")
    ca.add_argument(
        "--class", dest="data_class", required=True, choices=[c.value for c in DataClass],
        help="the class of what its operations return",
    )  # fmt: skip
    cl = c.add_parser("list", help="Connections of a Namespace")
    cl.add_argument("--namespace", "-n", default=DEFAULT_NAMESPACE)
    for name in ("disable", "enable"):
        p = c.add_parser(name, help=f"{name} a Connection: the next call in its Namespace")
        p.add_argument("name")
        p.add_argument("--namespace", "-n", default=DEFAULT_NAMESPACE)


class CliError(Exception):
    pass


async def _owner(db: AsyncSession) -> User | None:
    return await db.scalar(
        select(User).where(User.role == "owner").order_by(User.created_at).limit(1)
    )


async def _provider(db: AsyncSession, name: str) -> ToolProvider:
    row = await db.scalar(select(ToolProvider).where(ToolProvider.name == name))
    if row is None:
        raise CliError(f"no provider {name}")
    return row


async def _op(db: AsyncSession, provider: ToolProvider, name: str) -> Operation:
    row = await db.scalar(
        select(Operation).where(Operation.provider_id == provider.id, Operation.name == name)
    )
    if row is None:
        raise CliError(f"provider {provider.name} has no operation {name}")
    return row


async def _print_provider(db: AsyncSession, provider: ToolProvider) -> None:
    state = "enabled" if provider.enabled else "disabled"
    where = provider.url or "inside the core"
    version = provider.server_version or "-"
    print(f"{provider.name}: {provider.kind.value}, {state}, {where}, {version}")
    ops = (
        await db.scalars(
            select(Operation).where(Operation.provider_id == provider.id).order_by(Operation.name)
        )
    ).all()
    for op in ops:
        flag = "" if op.enabled else ", disabled"
        print(
            f"  {catalog.ref(provider, op)}: {op.state.value}{flag}, effect {op.effect.value}, "
            f"contract {op.contract_version[:12] or '-'}"
        )
        if op.description:
            print(f"    {op.description}")


async def _tool(db: AsyncSession, a: argparse.Namespace) -> int:
    owner = await _owner(db)
    actor = owner.id if owner else None
    if a.tool_cmd == "list":
        for p in (await db.scalars(select(ToolProvider).order_by(ToolProvider.created_at))).all():
            await _print_provider(db, p)
        return 0
    if a.tool_cmd == "add":
        schema = json.loads(a.config_schema.read_text("utf-8")) if a.config_schema else None
        provider = await catalog.register(
            db, default_http, actor, a.name, a.url,
            requires_connection=a.requires_connection, config_schema=schema,
        )  # fmt: skip
        await db.commit()
        await _print_provider(db, provider)
        print("every operation waits for `yorath tool confirm`: nothing is callable yet")
        return 0
    provider = await _provider(db, a.provider)
    if a.tool_cmd == "refresh":
        result = await catalog.refresh(db, default_http, provider, actor)
        for what in ("added", "updated", "changed", "removed"):
            names = getattr(result, what)
            if names:
                print(f"{what}: {', '.join(names)}")
        await _print_provider(db, provider)
        return 0
    if a.tool_cmd == "confirm":
        await catalog.confirm(db, await _op(db, provider, a.operation), actor, Effect(a.effect))
    elif a.operation:
        op = await _op(db, provider, a.operation)
        await catalog.set_operation_enabled(db, op, actor, a.tool_cmd == "enable")
    else:
        await catalog.set_provider_enabled(db, provider, actor, a.tool_cmd == "enable")
    await _print_provider(db, provider)
    return 0


async def _namespace(db: AsyncSession, name: str) -> Namespace:
    row = await db.scalar(select(Namespace).where(Namespace.name == name))
    if row is None:
        raise CliError(f"no Namespace {name}")
    return row


def _print_connection(view: connections.ConnectionView) -> None:
    state = "enabled" if view.enabled else "disabled"
    allowed = ", ".join(view.allowed_operations) or "no operation"
    secret = "secret set" if view.secret_set else "no secret"
    print(
        f"{view.namespace}/{view.name}: {view.provider}, {state}, class {view.data_class}, "
        f"allows {allowed}, {secret}, "
        f"config {json.dumps(view.config, ensure_ascii=False)}"
    )


async def _connection(db: AsyncSession, a: argparse.Namespace, secrets: DbSecretStore) -> int:
    owner = await _owner(db)
    actor = owner.id if owner else None
    namespace = await _namespace(db, a.namespace)
    if a.connection_cmd == "list":
        for row in await connections.in_namespace(db, namespace.id):
            _print_connection(await connections.view(db, row))
        return 0
    if a.connection_cmd == "add":
        config: Any = json.loads(a.config)
        if not isinstance(config, dict):
            raise CliError("--config is a JSON object")
        secret = sys.stdin.read().strip() if a.secret_stdin else None
        row = await connections.create(
            db, secrets, namespace.id, actor, name=a.name, provider=a.provider, config=config,
            secret=secret or None,
            allowed_operations=[o.strip() for o in a.allow.split(",") if o.strip()],
            data_class=DataClass(a.data_class),
        )  # fmt: skip
        await db.commit()
        _print_connection(await connections.view(db, row))
        return 0
    found = await db.scalar(
        select(Connection).where(Connection.namespace_id == namespace.id, Connection.name == a.name)
    )
    if found is None:
        raise CliError(f"no connection {a.name} in {namespace.name}")
    await connections.set_enabled(db, found, actor, a.connection_cmd == "enable")
    _print_connection(await connections.view(db, found))
    return 0


async def run(a: argparse.Namespace) -> int:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    try:
        sessions = make_sessions(engine)
        async with sessions() as db:
            if a.cmd == "tool":
                return await _tool(db, a)
            return await _connection(db, a, DbSecretStore(sessions, settings.secret_key))
    except (catalog.CatalogError, connections.ConnectionSetupError) as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
        return 2
    except (CliError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        await engine.dispose()
