"""The MCP server of the Zammad connector and its two operations.

Zammad REST API (https://docs.zammad.org/en/latest/api/intro.html): ``Authorization: Token
token=<token>``; ``GET /api/v1/tickets/{id}?expand=true`` gives the ticket with its group name,
``GET /api/v1/ticket_articles/by_ticket/{id}`` its articles, ``POST /api/v1/ticket_articles``
adds one. An internal note is an article with ``type: note`` and ``internal: true``: Zammad shows
it to agents only and sends nothing to the customer.
"""

import base64
import binascii
import json
from collections.abc import Callable
from typing import Annotated, Any

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel

NAME = "yorath-zammad"
VERSION = "0.1.0"
CONFIG_HEADER = "x-yorath-connection-config"
TIMEOUT_SECONDS = 20.0
MAX_BODY = 20_000

# what a Yorath Connection of this provider holds besides the token (``--config-schema``)
CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["url", "group"],
    "properties": {
        "url": {"type": "string", "pattern": "^https?://", "description": "Zammad address"},
        "group": {"type": "string", "minLength": 1, "description": "the queue (Zammad group)"},
    },
    "additionalProperties": False,
}

HttpFactory = Callable[[str, str], httpx.AsyncClient]


def default_http(base_url: str, token: str) -> httpx.AsyncClient:
    """A client of one Zammad; honours ``HTTPS_PROXY`` like any outbound call of Yorath."""
    return httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        headers={"Authorization": f"Token token={token}", "Accept": "application/json"},
        timeout=TIMEOUT_SECONDS,
    )


class Article(BaseModel):
    id: int
    sender: str | None
    author: str | None  # the From of the article
    internal: bool
    created_at: str | None
    body: str


class Thread(BaseModel):
    ticket_id: int
    number: str | None
    title: str | None
    articles: list[Article]


class Note(BaseModel):
    ticket_id: int
    article_id: int
    internal: bool


class Failure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _error(code: str, message: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=f"{code}: {message}")],
        structured_content={"code": code, "message": message},
        is_error=True,
    )


def _ok(value: BaseModel) -> CallToolResult:
    data = value.model_dump(mode="json")
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
        structured_content=data,
    )


def connection(ctx: Context) -> tuple[str, str, str]:
    """Address, queue and token of the Yorath Connection of this call."""
    request = ctx.request_context.request
    headers = {k.lower(): v for k, v in request.headers.items()} if request is not None else {}
    scheme, _, token = headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise Failure("tool_error", "the connection has no Zammad token")
    try:
        config = json.loads(base64.b64decode(headers.get(CONFIG_HEADER, ""), validate=True))
    except binascii.Error, ValueError:
        raise Failure("tool_error", "the connection settings are missing or unreadable") from None
    url, group = config.get("url"), config.get("group")
    if not isinstance(url, str) or not isinstance(group, str) or not url or not group:
        raise Failure("tool_error", "the connection needs url and group")
    return url, group, token.strip()


async def _ticket_in_queue(http: httpx.AsyncClient, ticket_id: int, group: str) -> dict[str, Any]:
    """The ticket, when it is in the queue of the Connection; ``not_found`` otherwise, without a
    word about whether it exists elsewhere."""
    missing = Failure("not_found", f"ticket {ticket_id} is not in this queue")
    try:
        r = await http.get(f"/api/v1/tickets/{ticket_id}", params={"expand": "true"})
    except httpx.HTTPError as exc:
        raise Failure("tool_error", f"Zammad did not answer ({type(exc).__name__})") from exc
    if r.status_code in (403, 404):
        raise missing
    if r.status_code == 401:
        raise Failure("tool_error", "Zammad refused the token of the connection")
    if r.status_code != 200:
        raise Failure("tool_error", f"Zammad answered {r.status_code}")
    ticket = r.json()
    if ticket.get("group") != group:
        raise missing
    return ticket


def build_server(http: HttpFactory = default_http, *, allowed_hosts: list[str] | None = None):
    """The MCP server; ``http`` makes the Zammad client of a call (tests put a fake Zammad here).
    Returns the ``MCPServer`` and its Streamable HTTP ASGI app."""
    server = MCPServer(NAME, version=VERSION)

    async def read_thread(ticket_id: int, ctx: Context) -> Annotated[CallToolResult, Thread]:
        """Read the articles of a ticket in the queue of the connection: who wrote, whether the
        article is internal, and its text."""
        try:
            url, group, token = connection(ctx)
            async with http(url, token) as client:
                ticket = await _ticket_in_queue(client, ticket_id, group)
                r = await client.get(f"/api/v1/ticket_articles/by_ticket/{ticket_id}")
                if r.status_code != 200:
                    raise Failure("tool_error", f"Zammad answered {r.status_code}")
                articles = [
                    Article(
                        id=a["id"], sender=a.get("sender"), author=a.get("from"),
                        internal=bool(a.get("internal")), created_at=a.get("created_at"),
                        body=str(a.get("body") or "")[:MAX_BODY],
                    )
                    for a in r.json()
                ]  # fmt: skip
        except Failure as exc:
            return _error(exc.code, str(exc))
        except httpx.HTTPError as exc:
            return _error("tool_error", f"Zammad did not answer ({type(exc).__name__})")
        return _ok(
            Thread(
                ticket_id=ticket_id, number=ticket.get("number"), title=ticket.get("title"),
                articles=articles,
            )
        )  # fmt: skip

    async def create_internal_note(
        ticket_id: int, body: str, ctx: Context
    ) -> Annotated[CallToolResult, Note]:
        """Add an internal note to a ticket in the queue of the connection: only helpdesk staff
        see it, the customer gets nothing. Use it for a draft answer."""
        if not body.strip():
            return _error("invalid_arguments", "the note is empty")
        try:
            url, group, token = connection(ctx)
            async with http(url, token) as client:
                await _ticket_in_queue(client, ticket_id, group)
                r = await client.post(
                    "/api/v1/ticket_articles",
                    json={
                        "ticket_id": ticket_id, "body": body[:MAX_BODY],
                        "content_type": "text/plain", "type": "note", "internal": True,
                    },
                )  # fmt: skip
                if r.status_code not in (200, 201):
                    raise Failure("tool_error", f"Zammad answered {r.status_code}")
                article = r.json()
        except Failure as exc:
            return _error(exc.code, str(exc))
        except httpx.HTTPError as exc:
            return _error("tool_error", f"Zammad did not answer ({type(exc).__name__})")
        return _ok(Note(ticket_id=ticket_id, article_id=int(article["id"]), internal=True))

    server.add_tool(
        read_thread, name="read_thread",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
    )  # fmt: skip
    server.add_tool(
        create_internal_note, name="create_internal_note",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                    idempotent_hint=False, open_world_hint=True),
    )  # fmt: skip
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=allowed_hosts is not None,
        allowed_hosts=allowed_hosts or [],
    )
    app = server.streamable_http_app(
        stateless_http=True, json_response=True, transport_security=security
    )
    return server, app
