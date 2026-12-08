"""A second, different HTTP client for the operations API: the workflow of the Dify DSL example run
node by node, with its requests sent as raw ASGI messages (no httpx).

It plays only the part of Dify that matters to Yorath: an HTTP Request node is rendered from the
DSL (``{{#node.variable#}}``) and sent as it is written; a code node runs the Python of the DSL; the
model node calls ``/v1/chat/completions`` as an OpenAI-compatible provider of Dify would. The
answers of Yorath are what the test compares with the Python client.
"""

import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

VAR = re.compile(r"\{\{#([A-Za-z_]+)\.([A-Za-z_]+)#\}\}")


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


async def asgi_request(
    app: Any, method: str, url: str, headers: dict[str, str], body: bytes = b""
) -> Answer:
    """One HTTP request as ASGI messages, straight to the application."""
    path, _, query = url.partition("?")
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
        "root_path": "", "server": ("yorath", 80), "client": ("198.51.100.7", 40000),
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        + [(b"host", b"yorath"), (b"content-length", str(len(body)).encode())],
    }  # fmt: skip
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    out: dict[str, Any] = {"body": b""}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            out["status"] = message["status"]
            out["headers"] = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            out["body"] += message.get("body", b"")

    await app(scope, receive, send)
    return Answer(out["status"], out["headers"], out["body"])


def load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def http_nodes(dsl: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        n["id"]: n["data"] for n in dsl["workflow"]["graph"]["nodes"]
        if n["data"]["type"] == "http-request"
    }  # fmt: skip


@dataclass
class DifyRun:
    """One run of the DSL workflow: ``env`` as the app's environment variables, ``inputs`` of the
    start node; ``answers`` keeps every Yorath answer by node id."""

    app: Any
    dsl: dict[str, Any]
    env: dict[str, str]
    run_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    values: dict[str, dict[str, Any]] = field(default_factory=dict)
    answers: dict[str, Answer] = field(default_factory=dict)

    def render(self, text: str) -> str:
        def one(m: re.Match[str]) -> str:
            node, var = m.group(1), m.group(2)
            if node == "env":
                return self.env[var]
            if node == "sys" and var == "workflow_run_id":
                return self.run_id
            return str(self.values[node][var])

        return VAR.sub(one, text)

    async def _http(self, node_id: str, data: dict[str, Any]) -> None:
        url = self.render(data["url"]).removeprefix(self.env["YORATH_URL"])
        headers = dict(
            line.split(":", 1) for line in self.render(data["headers"]).splitlines() if line
        )
        body = self.render(data["body"]["data"][0]["value"]).encode()
        answer = await asgi_request(self.app, data["method"].upper(), url, headers, body)
        self.answers[node_id] = answer
        self.values[node_id] = {"body": answer.body.decode(), "status_code": answer.status}

    def _code(self, node_id: str, data: dict[str, Any]) -> None:
        scope: dict[str, Any] = {}
        exec(data["code"], scope)  # noqa: S102 — the Python of the example DSL itself
        args = {
            v["variable"]: self.values[v["value_selector"][0]][v["value_selector"][1]]
            for v in data["variables"]
        }
        self.values[node_id] = scope["main"](**args)

    async def _llm(self, node_id: str, data: dict[str, Any]) -> None:
        """Dify's OpenAI-compatible provider: the same key, the base URL of Yorath's /v1."""
        messages = [{"role": m["role"], "content": self.render(m["text"])}
                    for m in data["prompt_template"]]  # fmt: skip
        headers = {"Authorization": f"Bearer {self.env['YORATH_KEY']}",
                   "X-Yorath-Run": self.run_id, "Content-Type": "application/json"}  # fmt: skip
        body = json.dumps({"messages": messages}).encode()
        answer = await asgi_request(self.app, "POST", "/v1/chat/completions", headers, body)
        self.answers[node_id] = answer
        text = answer.json()["choices"][0]["message"]["content"] if answer.status == 200 else ""
        self.values[node_id] = {"text": text}

    async def run(self, inputs: dict[str, Any], *, until: str | None = None) -> DifyRun:
        """Every node along the edges; stops after ``until``, or at the first answer that is not
        200 (Dify would fail the run there)."""
        nodes = {n["id"]: n["data"] for n in self.dsl["workflow"]["graph"]["nodes"]}
        nxt = {e["source"]: e["target"] for e in self.dsl["workflow"]["graph"]["edges"]}
        node: str | None = "start"
        self.values["start"] = dict(inputs)
        while node is not None and node in nodes:
            data = nodes[node]
            if data["type"] == "http-request":
                await self._http(node, data)
            elif data["type"] == "code":
                self._code(node, data)
            elif data["type"] == "llm":
                await self._llm(node, data)
            if node == until or (node in self.answers and self.answers[node].status != 200):
                break
            node = nxt.get(node)
        return self
