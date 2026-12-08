"""A Namespace gateway and the core: the settings come down, the events go up.

The gateway holds no state of its own. It asks the core for the settings of its Namespace every
few seconds with its gateway key and keeps the last answer in memory; the secrets in it are never
written to disk. Without settings it refuses everything; after ``max_age`` seconds without the core
the last settings expire and it refuses everything again. Events are folded and queued in memory
and sent in batches; when the queue is full, reads are dropped first and refusals last.
"""

import json
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from yorath.enforcement.nsgateway.rules import Config, Resource

POLL_SECONDS = 3.0
MAX_AGE_SECONDS = 600.0  # how long the last settings live without the core
QUEUE_LIMIT = 10_000
FOLD_SECONDS = 60.0  # one refusal event per address and reason in this time, with a count
BATCH = 500

# (status, etag, body); raises OSError when the core is not reachable
Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, str | None, bytes]]


def http_transport(core_url: str, timeout: float = 5.0) -> Transport:
    """The core over plain HTTP, directly: the gateway does not go through itself."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(method: str, path: str, headers: dict[str, str], body: bytes | None):
        request = urllib.request.Request(
            core_url.rstrip("/") + path, data=body, method=method, headers=headers
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                return response.status, response.headers.get("ETag"), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers.get("ETag"), exc.read()

    return call


def parse_config(data: dict[str, Any]) -> Config:
    return Config(
        namespace=data["namespace"],
        mode=data["mode"],
        token=data.get("token"),
        resources=tuple(
            Resource(
                name=r["name"], hosts=tuple(r["hosts"]), access=r["access"],
                protocol=r.get("protocol", "http"), upstream=r.get("upstream"),
                listen_port=r.get("listen_port"), auth_scheme=r.get("auth_scheme", "none"),
                auth_header=r.get("auth_header"), auth_prefix=r.get("auth_prefix"),
                secret=r.get("secret"), paths=tuple(r.get("paths", ())),
                enabled=r.get("enabled", True), managed=r.get("managed", False),
            )
            for r in data.get("resources", ())
        ),
        dismissed=frozenset((h, int(p)) for h, p in data.get("dismissed", ())),
    )  # fmt: skip


@dataclass
class Events:
    """The queue of what the gateway saw. A refusal and a learned address are folded: the first
    one goes out at once, the repeats of the next ``FOLD_SECONDS`` as one event with a count.
    Reads are only counted."""

    limit: int = QUEUE_LIMIT
    clock: Callable[[], float] = time.time
    _queue: list[dict[str, Any]] = field(default_factory=list)
    _folded: OrderedDict[tuple, dict[str, Any]] = field(default_factory=OrderedDict)
    _reads: dict[tuple[str | None, str], dict[str, Any]] = field(default_factory=dict)
    dropped: int = 0

    def read(self, resource: str | None, host: str, size: int = 0) -> None:
        row = self._reads.setdefault(
            (resource, host),
            {"type": "read", "resource": resource, "host": host, "count": 0, "bytes": 0},
        )
        row["count"] += 1
        row["bytes"] += size
        row["at"] = self.clock()

    def add(self, kind: str, **fields: Any) -> None:
        """``blocked`` and ``learned`` are folded by address and reason; the rest go as they are."""
        now = self.clock()
        event = {"type": kind, "at": now, "count": 1, **fields}
        if kind not in ("blocked", "learned"):
            self._push(event)
            return
        key = (kind, fields.get("host"), fields.get("port"), fields.get("reason"))
        seen = self._folded.get(key)
        if seen is None or now - seen["since"] >= FOLD_SECONDS:
            if seen is not None and seen["pending"]:
                self._push(seen["pending"])
            self._folded[key] = {"since": now, "pending": None}
            self._folded.move_to_end(key)
            while len(self._folded) > self.limit:
                _, old = self._folded.popitem(last=False)
                if old["pending"]:
                    self._push(old["pending"])
            self._push(event)
            return
        if seen["pending"] is None:
            seen["pending"] = {**event, "count": 0}
        seen["pending"]["count"] += 1
        seen["pending"]["at"] = now

    def _push(self, event: dict[str, Any]) -> None:
        self._queue.append(event)
        if len(self._queue) <= self.limit:
            return
        # full: a write that passed goes before a refusal, the oldest first
        for kind in ("allowed", "failed", "learned", "blocked"):
            index = next((i for i, e in enumerate(self._queue) if e["type"] == kind), None)
            if index is not None:
                del self._queue[index]
                self.dropped += 1
                return

    def take(self, everything: bool = False) -> list[dict[str, Any]]:
        """The next batch to send; folded repeats whose time has come, and the read counters."""
        now = self.clock()
        for seen in self._folded.values():
            if seen["pending"] and (everything or now - seen["since"] >= FOLD_SECONDS):
                self._push(seen["pending"])
                seen["pending"], seen["since"] = None, now
        batch, self._queue = self._queue[:BATCH], self._queue[BATCH:]
        batch.extend(self._reads.values())
        self._reads = {}
        return batch

    def give_back(self, batch: list[dict[str, Any]]) -> None:
        """A batch the core did not take: reads are lost (they are counters), the rest waits."""
        self._queue[:0] = [e for e in batch if e["type"] != "read"]
        del self._queue[: max(0, len(self._queue) - self.limit)]

    def __len__(self) -> int:
        return len(self._queue)


@dataclass
class Sync:
    namespace: str
    key: str
    transport: Transport
    clock: Callable[[], float] = time.monotonic
    max_age: float = MAX_AGE_SECONDS
    events: Events = field(default_factory=Events)
    _config: Config | None = None
    _etag: str | None = None
    _fresh_at: float | None = None
    last_error: str | None = None

    @property
    def config(self) -> Config | None:
        """The settings to decide by; ``None`` when never received, expired, or the mode is off."""
        if self._config is None or self._fresh_at is None:
            return None
        if self.clock() - self._fresh_at > self.max_age:
            return None
        return self._config if self._config.mode in ("enforce", "learn") else None

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}

    def poll(self) -> bool:
        """One request for the settings. ``False`` when the core did not answer with them."""
        headers = self._headers()
        if self._etag and self._config is not None:
            headers["If-None-Match"] = self._etag
        try:
            status, etag, body = self.transport(
                "GET", f"/egress-gateway/config?namespace={self.namespace}", headers, None
            )
        except OSError as exc:
            self.last_error = f"core unreachable: {exc}"
            return False
        if status == 304:
            self._fresh_at, self.last_error = self.clock(), None
            return True
        if status != 200:
            # the key was revoked or the Namespace is gone: nothing to decide by any more
            if status in (401, 403, 404):
                self._config = self._etag = None
            self.last_error = f"core answered {status}"
            return False
        try:
            self._config = replace(parse_config(json.loads(body)), gateway_key=self.key)
        except (ValueError, KeyError, TypeError) as exc:
            self.last_error = f"settings not understood: {exc}"
            return False
        self._etag, self._fresh_at, self.last_error = etag, self.clock(), None
        return True

    def send(self, batch: list[dict[str, Any]]) -> bool:
        """One batch of events to the core; ``False`` when the core did not take it."""
        body = json.dumps({"namespace": self.namespace, "events": batch}).encode()
        try:
            status, _, _ = self.transport("POST", "/egress-gateway/events", self._headers(), body)
        except OSError:
            return False
        return status in (200, 202, 204)

    def flush(self, everything: bool = False) -> int:
        """Send one batch of events; the number sent. A batch the core refused waits."""
        batch = self.events.take(everything)
        if not batch:
            return 0
        if not self.send(batch):
            self.events.give_back(batch)
            return 0
        return len(batch)
