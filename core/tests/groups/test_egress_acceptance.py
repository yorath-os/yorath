"""Acceptance criterion 18 (decision 51), automatically: two Namespaces with gateways in mode
``enforce`` on one node, started by the code of the node service on the real Docker, and in each a
container of Python 3.13 with the same scenario, which knows only the addresses of resources and
the Namespace token.

Needs Docker with the image ``yorath-ns-gateway:<version>`` (``make build``) and
``python:3.13-slim``. Without them the module fails: it does not skip (R3).
"""

import asyncio
import json
import platform
import subprocess
from pathlib import Path

import pytest

from tests.fixtures.corpus import AGENTS_DIR
from tests.fixtures.egress import add_resource, audit_of, gateway_world, set_mode
from tests.fixtures.namespaces import ns
from tests.fixtures.nsgateway import MANIFEST, System, free_port, serve, until
from yorath.control.journal import AuditEventType
from yorath.runtime.connected import ns_gateways
from yorath.runtime.connected.node_agent import DockerSdk, NodeSettings

pytestmark = pytest.mark.group
SCENARIO = (Path(__file__).resolve().parents[1] / "fixtures" / "scenario.py").read_text()
RUNTIME_IMAGE = MANIFEST.namespace_gateway.python  # python:3.13-slim
SPACES = ("alpha", "beta")
DESK = "http://helpdesk.yorath.internal"


def docker_host() -> str:
    """The address of this machine as a container sees it."""
    if platform.system() != "Linux":
        return "host.docker.internal"
    out = subprocess.run(
        ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return out.stdout.strip()


async def scenario(space: str, token: str, ca: str, steps: list[list]) -> dict:
    """Runs the scenario in a container attached to the Namespace network and nothing else."""
    process = await asyncio.create_subprocess_exec(
        "docker", "run", "--rm", "-i", "--network", ns_gateways.network_name(space),
        "-e", "GW_CA", "-e", "NS_TOKEN", "-e", "NS_NAME", "-e", "STEPS", RUNTIME_IMAGE,
        "python", "-",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin", "GW_CA": ca,
             "NS_TOKEN": token, "NS_NAME": space, "STEPS": json.dumps(steps)},
    )  # fmt: skip
    out, err = await asyncio.wait_for(process.communicate(SCENARIO.encode()), 120)
    assert process.returncode == 0, err.decode()[-2000:]
    return json.loads(out)


class Node:
    """The node service of the acceptance: the real reconcile on the real Docker."""

    def __init__(self, core_url: str) -> None:
        self.docker, self.core_url = DockerSdk(NodeSettings()), core_url
        self.wanted: dict[str, str] = {}  # namespace → gateway key

    async def reconcile(self) -> dict[str, dict]:
        desired = [
            {"namespace": n, "key": k, "core_url": self.core_url, "mail": [], "aliases": []}
            for n, k in self.wanted.items()
        ]
        reports = await asyncio.to_thread(
            ns_gateways.reconcile, desired, self.docker, MANIFEST, "bridge"
        )
        return {r["namespace"]: r for r in reports}

    async def running(self, space: str) -> str:
        """Waits for the gateway container of the Namespace; its root certificate."""

        async def check():
            report = (await self.reconcile())[space]
            assert report["state"] != "failed", report
            return report.get("ca")

        return await until(check, f"the gateway of {space} is running", 60)

    async def cleanup(self) -> None:
        self.wanted = {}
        await self.reconcile()
        for space in (*SPACES, "gamma"):
            for kind, name in (
                ("network", ns_gateways.network_name(space)),
                ("volume", ns_gateways.volume_name(space)),
            ):
                await asyncio.to_thread(
                    subprocess.run, ["docker", kind, "rm", name], capture_output=True
                )


@pytest.mark.covers("INV-EGR-1", "INV-EGR-2", "INV-EGR-3", "INV-EGR-4", "INV-EGR-5")
async def test_criterion_18_two_namespaces_one_scenario(make_app, session, tmp_path):
    host = docker_host()
    core_port = free_port()
    core_url = f"http://{host}:{core_port}"
    w, keys, tokens = await gateway_world(
        session, lambda **kw: make_app(**kw, namespace_gateway_core_url=core_url), tmp_path,
        extra={"model-api": (AGENTS_DIR / "model-api.md").read_text(encoding="utf-8")},
    )  # fmt: skip
    api_keys = {}
    for space, admin in (("alpha", "alice"), ("beta", "bob")):
        r = await w.users[admin].post("/api-keys", json={"name": "runtime"}, headers=ns(space))
        assert r.status_code == 201, r.text
        api_keys[space] = r.json()["key"]
    core = await serve(w.app, core_port, host="0.0.0.0")
    systems = {space: System(f"{space}-desk") for space in SPACES}
    served = {space: await serve(systems[space], host="0.0.0.0") for space in SPACES}
    extra = System("extra")
    extra_served = await serve(extra, host="0.0.0.0")
    secrets = {space: f"{space}-desk-secret-88" for space in SPACES}
    for space, admin in (("alpha", "alice"), ("beta", "bob")):
        r = await add_resource(
            w.users[admin], space, name="helpdesk", kind="external_service",
            hosts=["helpdesk.yorath.internal"], upstream=f"http://{host}:{served[space].port}",
            auth_scheme="header", auth_header="Authorization", auth_prefix="Token token=",
            secret=secrets[space], access="write",
        )  # fmt: skip
        assert r.status_code == 201, r.text
        # the same system once more, opened for reading only
        r = await add_resource(
            w.users[admin], space, name="reports", kind="external_service",
            hosts=["reports.yorath.internal"], upstream=f"http://{host}:{served[space].port}",
            auth_scheme="bearer", secret=secrets[space], access="read",
        )  # fmt: skip
        assert r.status_code == 201, r.text
    node = Node(core_url)
    await node.cleanup()
    try:
        node.wanted = dict(keys)
        ca = {space: await node.running(space) for space in SPACES}
        extra_url = f"http://{host}:{extra_served.port}/open"
        steps = [
            ["tickets", "GET", f"{DESK}/api/v1/tickets/1", True],
            ["tickets over tls", "GET", "https://helpdesk.yorath.internal/api/v1/tickets/1", True],
            ["write", "POST", f"{DESK}/api/v1/tickets", True],
            ["read-only write", "POST", "https://reports.yorath.internal/api/report", True],
            ["read-only read", "GET", "https://reports.yorath.internal/api/report", True],
            ["unknown", "GET", extra_url, False],
            ["operations", "GET", "http://yorath.NS.yorath.internal/api/v1/slots", False],
            ["core panel", "GET", "http://yorath.NS.yorath.internal/namespaces", False],
        ]

        async def settings_arrived():
            got = await scenario("alpha", tokens["alpha"], ca["alpha"], [steps[0]])
            return got["steps"]["tickets"].get("status") == 200

        await until(settings_arrived, "the gateway of alpha has its settings", 60)
        got = {}
        for space in SPACES:
            mine = json.loads(json.dumps(steps).replace("yorath.NS.", f"yorath.{space}."))
            other = "beta" if space == "alpha" else "alpha"
            models = f"http://yorath.{space}.yorath.internal/v1/models"
            mine += [
                ["own key", "GET", models, api_keys[space]],
                ["key of the other", "GET", models, api_keys[other]],
            ]
            got[space] = await scenario(space, tokens[space], ca[space], mine)

        for space in SPACES:
            result, s = got[space], got[space]["steps"]
            assert (result["python"][:4], result["strict"]) == ("3.13", True)
            # (a) the same scenario reaches the system of its own Namespace, with its secret
            for step in ("tickets", "tickets over tls"):
                assert (s[step]["status"], s[step]["body"]["system"]) == (200, f"{space}-desk"), (
                    step
                )
                assert (
                    s[step]["body"]["headers"]["authorization"] == f"Token token={secrets[space]}"
                )
            # (c) a read-only resource refuses POST and serves GET
            assert (s["read-only write"]["status"], s["read-only write"]["body"]["reason"]) == (
                403, "write_not_allowed",
            )  # fmt: skip
            assert s["read-only read"]["status"] == 200
            assert (
                s["read-only read"]["body"]["headers"]["authorization"]
                == f"Bearer {secrets[space]}"
            )
            # (b) an address without a resource is refused
            assert (s["unknown"]["status"], s["unknown"]["body"]["reason"]) == (403, "no_resource")
            # (d) nothing is reachable past the gateway
            assert sorted(result["direct"]) == ["connect 1.1.1.1:443", "resolve example.org"]
            assert all(v.startswith("failed") for v in result["direct"].values()), result["direct"]
            # (h) the operations API of Yorath through the yorath resource; no other path
            assert s["operations"]["status"] == 401  # the core itself: no Deployment key was sent
            assert (s["core panel"]["status"], s["core panel"]["body"]["reason"]) == (
                403, "path_not_allowed",
            )  # fmt: skip
            # the keys of a Namespace work through its gateway only: its own key is served,
            # the key of the other Namespace is refused by Yorath
            assert (s["own key"]["status"], [m["id"] for m in s["own key"]["body"]["data"]]) == (
                200, ["local/default"],
            )  # fmt: skip
            assert (
                s["key of the other"]["status"], s["key of the other"]["body"]["error"]["code"],
            ) == (403, "key_of_another_namespace")  # fmt: skip
            # (a) the runtime holds the token and no real secret
            assert "NS_TOKEN" in result["environment"]
            assert secrets[space] not in json.dumps(result["environment"])
        # the same key presented past the gateway, straight to the core, opens nothing
        direct = await w.owner.get(
            "/v1/models", headers={"Authorization": f"Bearer {api_keys['alpha']}"}
        )
        assert (direct.status_code, direct.json()["error"]["code"]) == (403, "gateway_required")
        calls = {space: json.dumps(systems[space].calls) for space in SPACES}
        # the gateway key goes to Yorath only: no other system received it
        assert all(keys[space] not in calls[space] for space in SPACES)
        assert secrets["beta"] not in calls["alpha"] and secrets["alpha"] not in calls["beta"]
        assert all(tokens[space] not in calls[space] for space in SPACES)
        assert extra.calls == []
        posted = [c for c in systems["alpha"].calls if c["method"] == "POST"]
        assert [c["path"] for c in posted] == ["/api/v1/tickets"]  # the read-only POST never came

        # (g) the write is one event of the journal, with its path and answer
        async def writes():
            events = await audit_of(session, AuditEventType.EGRESS_ALLOWED)
            got = sorted(
                (str(e.namespace_id), e.details["resource"], e.details["path"], e.details["status"])
                for e in events
                if e.details.get("source") == "namespace"
            )
            return got if len(got) >= 2 else None

        assert await until(writes, "the writes in the audit", 20) == sorted(
            (str(w.namespaces[space]), "helpdesk", "/api/v1/tickets", 201) for space in SPACES
        )

        # (b) the refused address is a resource request; approved, it opens without a restart
        alice = w.users["alice"]

        async def requested():
            listed = (await alice.get("/egress/requests", headers=ns("alpha"))).json()
            return [q for q in listed if q["port"] == extra_served.port]

        request = (await until(requested, "the resource request", 20))[0]
        assert (request["host"], request["state"]) == (host, "pending")
        made = await alice.post(
            f"/egress/requests/{request['id']}/approve", headers=ns("alpha"),
            json={"name": "extra", "access": "read"},
        )  # fmt: skip
        assert made.status_code == 201, made.text
        container = await asyncio.to_thread(node.docker.find, ns_gateways.container_name("alpha"))

        async def opened():
            got = await scenario("alpha", tokens["alpha"], ca["alpha"], [steps[5]])
            return got["steps"]["unknown"].get("status") == 200

        await until(opened, "the approved address answers", 30)
        same = await asyncio.to_thread(node.docker.find, ns_gateways.container_name("alpha"))
        assert same.id == container.id  # the gateway was not restarted
        # in beta the same address stays closed
        closed = await scenario("beta", tokens["beta"], ca["beta"], [steps[5]])
        assert closed["steps"]["unknown"]["body"]["reason"] == "no_resource"

        # (f) mode learn opens neither the metadata address nor a service of Yorath itself
        assert (await set_mode(alice, "alpha", "learn")).status_code == 200
        learn_steps = [
            ["metadata", "GET", "http://169.254.169.254/latest/meta-data/", False],
            ["core directly", "GET", f"{core_url}/health", False],
            ["tickets", "GET", f"{DESK}/api/v1/tickets/1", True],
        ]

        async def learning():
            got = await scenario("alpha", tokens["alpha"], ca["alpha"], learn_steps)
            direct = got["steps"]["core directly"]
            # in enforce the core's address is ``no_resource``; in learn it is let through by the
            # mode and refused as a private address
            if direct.get("body", {}).get("reason") == "no_resource":
                return None
            return got

        learned = (await until(learning, "mode learn reached the gateway", 30))["steps"]
        assert (learned["metadata"]["status"], learned["metadata"]["body"]["reason"]) == (
            403, "always_denied",
        )  # fmt: skip
        core_direct = learned["core directly"]
        assert core_direct["status"] in (403, 502), core_direct
        assert "always_denied" in json.dumps(core_direct["body"])
        assert learned["tickets"]["status"] == 200  # the anchor: a resource still answers

        # (e) with the core stopped, a new gateway refuses everything
        await core.stop()
        gamma_key = "ygw_gamma-has-no-core"
        node.wanted = {**keys, "gamma": gamma_key}
        gamma_ca = await node.running("gamma")
        stopped = await scenario("gamma", "yns_gamma_x", gamma_ca, [steps[0]])
        assert stopped["steps"]["tickets"] == {
            "status": 503,
            "body": {"error": "egress_denied", "reason": "gateway_not_ready",
                     "host": "helpdesk.yorath.internal", "namespace": "gamma"},
        }  # fmt: skip
    finally:
        await node.cleanup()
        for s in (*served.values(), extra_served):
            await s.stop()
        if not core.task.done():
            await core.stop()
        await w.close()
