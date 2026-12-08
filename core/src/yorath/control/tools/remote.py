"""MCP clients of the catalog: an external server over Streamable HTTP, a built-in one in process.

An external server is reached through ``McpHttp``: a factory of the HTTP client with the headers of
one call. The default one honours ``HTTPS_PROXY``/``NO_PROXY`` like every outbound call of the
core, so on an installation the request leaves through the egress proxy of the node (decision 36);
tests put a third-party server behind an ASGI transport here.

A Connection reaches the external server only as headers of the MCP request: ``Authorization``
with its secret and ``X-Yorath-Connection-Config`` with its settings (base64 JSON). Nothing of it
is an argument of the tool, so neither the model nor a workflow sees it.
"""

import base64
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

CONFIG_HEADER = "X-Yorath-Connection-Config"
CONNECTION_HEADER = "X-Yorath-Connection"
REDACTED = "[redacted]"

McpHttp = Callable[[dict[str, str] | None], httpx2.AsyncClient]


def default_http(headers: dict[str, str] | None) -> httpx2.AsyncClient:
    return create_mcp_http_client(headers=headers)


@dataclass(frozen=True)
class ConnectionHandle:
    """What a call gets of its Connection inside the Gateway. ``secret`` never leaves it except as
    the ``Authorization`` header of the request to the provider (or this object for a built-in
    server in the same process)."""

    name: str
    config: dict[str, Any]
    secret: str | None = field(default=None, repr=False)

    def headers(self) -> dict[str, str]:
        out = {
            CONNECTION_HEADER: self.name,
            CONFIG_HEADER: base64.b64encode(
                json.dumps(self.config, sort_keys=True, ensure_ascii=False).encode()
            ).decode(),
        }
        if self.secret:
            out["Authorization"] = f"Bearer {self.secret}"
        return out

    def redact(self, text: str) -> str:
        """A server may echo the secret back: it does not reach the model, trace or audit."""
        return text.replace(self.secret, REDACTED) if self.secret else text


@dataclass(frozen=True)
class ListedTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    annotations: dict[str, Any]


@dataclass(frozen=True)
class Listing:
    server_name: str | None
    server_version: str | None
    tools: list[ListedTool]


def remote_client(url: str, http: httpx2.AsyncClient) -> Client:
    # no response cache: a refresh must see what the server says now
    return Client(streamable_http_client(url, http_client=http), cache=None)


async def _list(client: Client) -> list[ListedTool]:
    out: list[ListedTool] = []
    cursor: str | None = None
    while True:
        page = await client.list_tools(cursor=cursor)
        for tool in page.tools:
            out.append(
                ListedTool(
                    name=tool.name,
                    description=" ".join((tool.description or "").split()),
                    input_schema=dict(tool.input_schema or {}),
                    output_schema=dict(tool.output_schema) if tool.output_schema else None,
                    annotations=(
                        tool.annotations.model_dump(by_alias=True, exclude_none=True)
                        if tool.annotations
                        else {}
                    ),
                )
            )
        cursor = page.next_cursor
        if not cursor:
            return out


async def list_remote(url: str, http_factory: McpHttp) -> Listing:
    """``tools/list`` of an external server, every page, and its ``serverInfo``."""
    async with http_factory(None) as http, remote_client(url, http) as client:
        info = client.server_info
        tools = await _list(client)
    return Listing(info.name if info else None, info.version if info else None, tools)


async def list_inproc(server: Any) -> list[ListedTool]:
    async with Client(server) as client:
        return await _list(client)
