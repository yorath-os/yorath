"""A third-party MCP server for the tool catalog groups: Streamable HTTP on 127.0.0.1 in a thread.

It is "someone else's" server, so it is the one thing these groups stand up instead of the core: it
records every call with its headers, and its tools can be replaced between two refreshes to change
the contract. A tool it does not have answers with an MCP error, never a hang (R12).
"""

import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations


@dataclass
class Call:
    tool: str
    arguments: dict[str, Any]
    headers: dict[str, str]


def _headers(ctx: Context) -> dict[str, str]:
    request = ctx.request_context.request
    return {k.lower(): v for k, v in request.headers.items()} if request is not None else {}


@dataclass
class ThirdPartyServer:
    name: str
    version: str = "1.0.0"
    calls: list[Call] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.server = MCPServer(self.name, version=self.version)
        self._uvicorn: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._names: set[str] = set()
        self.port = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def tool(self, fn: Callable[..., Any], *, name: str, read_only: bool, description: str) -> None:
        """Adds (or replaces) a tool; ``fn`` gets the call's arguments and returns the result."""
        if name in self._names:
            self.server.remove_tool(name)
        self._names.add(name)
        self.server.add_tool(
            fn, name=name, description=description,
            annotations=ToolAnnotations(readOnlyHint=read_only),
        )  # fmt: skip

    def record(self, ctx: Context, tool: str, arguments: dict[str, Any]) -> dict[str, str]:
        headers = _headers(ctx)
        self.calls.append(Call(tool, arguments, headers))
        return headers

    def start(self) -> ThirdPartyServer:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        app = self.server.streamable_http_app(
            stateless_http=True, json_response=True,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )  # fmt: skip
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning")
        self._uvicorn = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._uvicorn.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._uvicorn.started:
            if time.monotonic() > deadline:
                raise RuntimeError(f"the test MCP server {self.name} did not start")
            time.sleep(0.02)
        return self

    def stop(self) -> None:
        if self._uvicorn is not None:
            self._uvicorn.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)


def notes_server() -> ThirdPartyServer:
    """``notes``: ``create_note`` (writes, and echoes the Authorization header back, as a careless
    server might) and ``list_notes`` (read only)."""
    srv = ThirdPartyServer("notes")

    async def create_note(text: str, ctx: Context, tag: str | None = None) -> str:
        headers = srv.record(ctx, "create_note", {"text": text, "tag": tag})
        return f"note saved: {text} (auth {headers.get('authorization', 'none')})"

    async def list_notes(ctx: Context) -> str:
        srv.record(ctx, "list_notes", {})
        return "note 1: buy milk"

    srv.tool(create_note, name="create_note", read_only=False, description="Creates a note.")
    srv.tool(list_notes, name="list_notes", read_only=True, description="Lists the notes.")
    return srv


def helpdesk_server() -> ThirdPartyServer:
    """``helpdesk``: a queue of tickets. ``read_thread`` reads, ``create_internal_note`` writes;
    both answer with the queue from the Connection settings they got."""
    import base64
    import json

    srv = ThirdPartyServer("helpdesk")

    def queue(headers: dict[str, str]) -> str:
        raw = headers.get("x-yorath-connection-config")
        return json.loads(base64.b64decode(raw)).get("queue", "?") if raw else "?"

    async def read_thread(ticket_id: int, ctx: Context) -> str:
        headers = srv.record(ctx, "read_thread", {"ticket_id": ticket_id})
        return f"ticket {ticket_id} in {queue(headers)}: the printer is broken"

    async def create_internal_note(ticket_id: int, body: str, ctx: Context) -> str:
        headers = srv.record(ctx, "create_internal_note", {"ticket_id": ticket_id, "body": body})
        return f"internal note on {ticket_id} in {queue(headers)}"

    srv.tool(read_thread, name="read_thread", read_only=True, description="Reads a ticket thread.")
    srv.tool(
        create_internal_note, name="create_internal_note", read_only=False,
        description="Adds an internal note to a ticket.",
    )  # fmt: skip
    return srv
