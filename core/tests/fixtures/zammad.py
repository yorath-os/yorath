"""A fake Zammad REST API (a third party, R1) and the Zammad connector of the distribution on top of
it, served over Streamable HTTP on 127.0.0.1 like any external MCP server.

The fake knows tickets with their group, articles, and API tokens with the groups each may read
(``None``: every group, like an admin token). It records every request; a route it does not know
answers 599 and is recorded in ``unexpected`` (R12).
"""

import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from yorath_zammad import CONFIG_SCHEMA, build_server

ZAMMAD_URL = "http://zammad.test"


@dataclass
class FakeZammad:
    tokens: dict[str, set[str] | None] = field(default_factory=dict)
    tickets: dict[int, dict[str, Any]] = field(default_factory=dict)
    articles: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    requests: list[tuple[str, str, Any]] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)
    stall: float = 0.0  # seconds to wait before creating an article: a server that hangs
    _next_article: int = 100

    def ticket(self, ticket_id: int, group: str, title: str, question: str) -> None:
        self.tickets[ticket_id] = {
            "id": ticket_id, "number": f"3100{ticket_id}", "title": title, "group": group,
        }  # fmt: skip
        self.articles[ticket_id] = [
            {
                "id": ticket_id * 10, "ticket_id": ticket_id, "from": "client@example.com",
                "sender": "Customer", "internal": False, "type": "email",
                "created_at": "2026-11-28T09:00:00Z", "body": question,
            }
        ]  # fmt: skip

    def notes(self, ticket_id: int) -> list[dict[str, Any]]:
        return [a for a in self.articles.get(ticket_id, []) if a["type"] == "note"]

    def _groups(self, request: Request) -> set[str] | None | bool:
        auth = request.headers.get("authorization", "")
        token = auth.removeprefix("Token token=")
        if not auth.startswith("Token token=") or token not in self.tokens:
            return False
        return self.tokens[token]

    def _visible(self, request: Request, ticket_id: int) -> dict[str, Any] | JSONResponse:
        groups = self._groups(request)
        if groups is False:
            return JSONResponse({"error": "authentication failed"}, 401)
        ticket = self.tickets.get(ticket_id)
        if ticket is None:
            return JSONResponse({"error": "Couldn't find Ticket"}, 404)
        if groups is not None and ticket["group"] not in groups:  # type: ignore[operator]
            return JSONResponse({"error": "Not authorized"}, 403)
        return ticket

    def app(self) -> FastAPI:
        api = FastAPI()

        @api.get("/api/v1/tickets/{ticket_id}")
        async def get_ticket(ticket_id: int, request: Request):
            self.requests.append(("GET", request.url.path, dict(request.query_params)))
            found = self._visible(request, ticket_id)
            return found

        @api.get("/api/v1/ticket_articles/by_ticket/{ticket_id}")
        async def by_ticket(ticket_id: int, request: Request):
            self.requests.append(("GET", request.url.path, None))
            found = self._visible(request, ticket_id)
            if isinstance(found, JSONResponse):
                return found
            return self.articles.get(ticket_id, [])

        @api.post("/api/v1/ticket_articles")
        async def create_article(request: Request):
            body = await request.json()
            self.requests.append(("POST", request.url.path, body))
            found = self._visible(request, int(body.get("ticket_id", 0)))
            if isinstance(found, JSONResponse):
                return found
            if self.stall:
                import asyncio

                await asyncio.sleep(self.stall)
            self._next_article += 1
            article = {
                "id": self._next_article, "ticket_id": body["ticket_id"], "from": "Yorath",
                "sender": "Agent", "internal": bool(body.get("internal")),
                "type": body.get("type", "note"), "created_at": "2026-11-28T09:05:00Z",
                "body": body["body"],
            }  # fmt: skip
            self.articles.setdefault(body["ticket_id"], []).append(article)
            return JSONResponse(article, 201)

        @api.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
        async def unknown(path: str, request: Request):
            self.unexpected.append(f"{request.method} /{path}")
            return JSONResponse({"error": f"the fake Zammad does not know /{path}"}, 599)

        return api

    def http(self):
        """The connector's factory of Zammad clients: every request goes to this fake."""
        app = self.app()

        def make(base_url: str, token: str) -> httpx.AsyncClient:
            return httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=base_url.rstrip("/"),
                headers={"Authorization": f"Token token={token}"}, timeout=30,
            )  # fmt: skip

        return make


class Connector:
    """The connector of the distribution served on 127.0.0.1 in a thread, Zammad behind it fake."""

    def __init__(self, zammad: FakeZammad) -> None:
        self.zammad = zammad
        self.server, self.asgi = build_server(zammad.http())
        self.port = 0
        self._uvicorn: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def start(self) -> Connector:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        config = uvicorn.Config(self.asgi, host="127.0.0.1", port=self.port, log_level="warning")
        self._uvicorn = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._uvicorn.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._uvicorn.started:
            if time.monotonic() > deadline:
                raise RuntimeError("the Zammad connector did not start")
            time.sleep(0.02)
        return self

    def stop(self) -> None:
        if self._uvicorn is not None:
            self._uvicorn.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)


__all__ = ["CONFIG_SCHEMA", "ZAMMAD_URL", "Connector", "FakeZammad"]
