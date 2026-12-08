"""A Namespace gateway and the core: settings with a lifetime, a bounded folded queue of events.

The core and the clock are explicit arguments (R4): the transport answers what the core answers."""

import json

import pytest

from yorath.enforcement.nsgateway.rules import Request, decide
from yorath.enforcement.nsgateway.sync import Events, Sync

SETTINGS = {
    "namespace": "alpha",
    "mode": "enforce",
    "token": "yns_alpha_Tk7fQ2xP9",
    "resources": [
        {"name": "pypi", "hosts": ["pypi.org"], "access": "read", "protocol": "http",
         "upstream": None, "listen_port": None, "auth_scheme": "none", "auth_header": None,
         "auth_prefix": None, "paths": [], "enabled": True, "managed": False, "secret": None},
    ],
    "dismissed": [["tracker.example.net", 443]],
}  # fmt: skip
PYPI = Request("https", "pypi.org", 443, "GET", "/simple/")


class Core:
    """The core as the gateway sees it: answers by a script, remembers what it was asked."""

    def __init__(self, settings: dict | None = SETTINGS) -> None:
        self.settings, self.status, self.down = settings, 200, False
        self.calls: list[tuple[str, str, dict, bytes | None]] = []
        self.events: list[dict] = []

    def __call__(self, method, path, headers, body):
        self.calls.append((method, path, headers, body))
        if self.down:
            raise OSError("connection refused")
        if method == "POST":
            if self.status != 200:
                return self.status, None, b""
            self.events.extend(json.loads(body)["events"])
            return 202, None, b"{}"
        if self.status != 200:
            return self.status, None, b""
        etag = f'"v{json.dumps(self.settings, sort_keys=True).__hash__()}"'
        if headers.get("If-None-Match") == etag:
            return 304, etag, b""
        return 200, etag, json.dumps(self.settings).encode()


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def gateway(core: Core, clock: Clock) -> Sync:
    return Sync("alpha", "ygw_key", core, clock=clock, events=Events(clock=clock))


@pytest.mark.covers("INV-EGR-5")
def test_before_the_first_settings_everything_is_refused():
    core, clock = Core(), Clock()
    core.down = True
    sync = gateway(core, clock)
    assert sync.poll() is False
    assert sync.config is None
    assert decide(sync.config, PYPI).reason == "gateway_not_ready"
    assert sync.last_error == "core unreachable: connection refused"
    # the anchor: with the core back the same request passes
    core.down = False
    assert sync.poll() is True
    assert decide(sync.config, PYPI).allow is True


@pytest.mark.covers("INV-EGR-5")
def test_the_last_settings_live_ten_minutes_without_the_core():
    core, clock = Core(), Clock()
    sync = gateway(core, clock)
    assert sync.poll() is True
    core.down = True
    clock.now += 599
    assert sync.poll() is False
    assert decide(sync.config, PYPI).allow is True  # still by the last settings
    clock.now += 2  # 601 seconds since the core last answered
    assert sync.config is None
    assert decide(sync.config, PYPI).reason == "gateway_not_ready"
    core.down = False
    assert sync.poll() is True
    assert decide(sync.config, PYPI).allow is True


def test_an_unchanged_answer_keeps_the_settings_fresh_and_sends_the_key():
    core, clock = Core(), Clock()
    sync = gateway(core, clock)
    sync.poll()
    clock.now += 500
    assert sync.poll() is True  # 304
    clock.now += 500  # 1000 s after the first answer, 500 s after the last
    assert sync.config is not None
    method, path, headers, _ = core.calls[1]
    assert (method, path) == ("GET", "/egress-gateway/config?namespace=alpha")
    assert headers["Authorization"] == "Bearer ygw_key"
    assert headers["If-None-Match"].startswith('"v')
    assert (sync.config.token, sync.config.dismissed) == (
        "yns_alpha_Tk7fQ2xP9", frozenset({("tracker.example.net", 443)}),
    )  # fmt: skip


@pytest.mark.covers("INV-EGR-5")
@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_revoked_key_drops_the_settings_at_once(status):
    core, clock = Core(), Clock()
    sync = gateway(core, clock)
    sync.poll()
    assert sync.config is not None
    core.status = status
    assert sync.poll() is False
    assert sync.config is None  # not after ten minutes: now
    assert sync.last_error == f"core answered {status}"


@pytest.mark.covers("INV-EGR-5")
def test_mode_off_and_a_broken_answer_give_no_settings():
    clock = Clock()
    off = gateway(Core({**SETTINGS, "mode": "off"}), clock)
    assert off.poll() is True and off.config is None
    broken = gateway(Core({"mode": "enforce"}), clock)  # no namespace: not understood
    assert broken.poll() is False and broken.config is None
    assert broken.last_error.startswith("settings not understood")


def test_a_server_error_keeps_the_last_settings_until_they_expire():
    core, clock = Core(), Clock()
    sync = gateway(core, clock)
    sync.poll()
    core.status = 500
    assert sync.poll() is False
    assert sync.config is not None
    clock.now += 601
    assert sync.config is None


# ---- events --------------------------------------------------------------------------------------


def test_refusals_are_folded_and_reads_are_counted():
    clock = Clock()
    events = Events(clock=clock)
    for _ in range(101):
        events.add("blocked", host="example.org", port=443, reason="no_resource", method="GET")
    events.add("blocked", host="example.org", port=443, reason="write_not_allowed")
    for _ in range(250):
        events.read("crm", "crm.alpha.yorath.internal", 10)
    first = events.take()
    assert [(e["type"], e.get("reason"), e["count"]) for e in first] == [
        ("blocked", "no_resource", 1),  # the first one goes out at once
        ("blocked", "write_not_allowed", 1),
        ("read", None, 250),
    ]
    assert first[2]["bytes"] == 2500
    assert events.take() == []  # the repeats wait for their minute
    clock.now += 60
    later = events.take()
    assert [(e["type"], e["reason"], e["count"]) for e in later] == [
        ("blocked", "no_resource", 100)
    ]


def test_a_write_and_a_failure_are_never_folded():
    events = Events(clock=Clock())
    for path in ("/a", "/a"):
        events.add("allowed", host="h", port=443, resource="desk", method="POST", path=path)
    events.add("failed", host="h", port=443, resource="desk")
    assert [e["type"] for e in events.take()] == ["allowed", "allowed", "failed"]


def test_a_full_queue_drops_writes_before_refusals():
    clock = Clock()
    events = Events(limit=3, clock=clock)
    events.add("allowed", host="a", port=1, method="POST")
    events.add("blocked", host="b", port=1, reason="no_resource")
    events.add("failed", host="c", port=1)
    events.add("blocked", host="d", port=1, reason="no_resource")  # the fourth: one must go
    assert events.dropped == 1
    assert [(e["type"], e["host"]) for e in events.take()] == [
        ("blocked", "b"), ("failed", "c"), ("blocked", "d"),
    ]  # fmt: skip


def test_events_wait_while_the_core_is_away_and_arrive_after():
    core, clock = Core(), Clock()
    sync = gateway(core, clock)
    sync.events.add("blocked", host="example.org", port=443, reason="no_resource")
    sync.events.read("pypi", "pypi.org")
    core.down = True
    assert sync.flush() == 0
    assert len(sync.events) == 1  # the refusal waits; the read counter of that batch is lost
    core.down = False
    assert sync.flush() == 1
    assert [(e["type"], e["host"]) for e in core.events] == [("blocked", "example.org")]
    body = json.loads(core.calls[-1][3])
    assert body["namespace"] == "alpha"
    assert sync.flush() == 0  # nothing is sent twice
