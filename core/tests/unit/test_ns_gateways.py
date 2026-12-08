"""Namespace gateways on a node (decision 51): the node service on a fake Docker."""

from pathlib import Path

from yorath.distribution.manifest import load_manifest
from yorath.runtime.connected.node_agent import Container
from yorath.runtime.connected.ns_gateways import reconcile

MANIFEST = load_manifest(Path(__file__).resolve().parents[3] / "distribution.yaml")
IMAGE = f"yorath-ns-gateway:{MANIFEST.distribution.version}"
CA = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"


class FakeDocker:
    """In-memory Docker: gateway containers, networks, volumes with files, an action log."""

    def __init__(self) -> None:
        self.containers: dict[str, Container] = {}
        self.specs: dict[str, dict] = {}
        self.images = {IMAGE}
        self.networks: set[str] = set()
        self.volumes: dict[str, dict[str, str]] = {}
        self.actions: list[str] = []
        self._n = 0

    def find(self, name):
        return self.containers.get(name)

    def gateways(self):
        return [c for c in self.containers.values() if "yorath.ns-gateway" in c.labels]

    def has_image(self, image):
        return image in self.images

    def ensure_network(self, name):
        if name not in self.networks:
            self.actions.append(f"network {name}")
            self.networks.add(name)

    def create_gateway(self, spec):
        self._n += 1
        cid = f"g{self._n}"
        self.specs[spec["name"]] = spec
        self.volumes.setdefault(spec["volume"], {})
        self.containers[spec["name"]] = Container(
            cid, spec["name"], spec["labels"], running=False, status="created"
        )
        self.actions.append(f"create {spec['name']}")
        return cid

    def start(self, container_id):
        for c in self.containers.values():
            if c.id == container_id:
                c.running, c.status = True, "running"
                self.actions.append(f"start {c.name}")

    def remove(self, container_id):
        name = next(n for n, c in self.containers.items() if c.id == container_id)
        self.actions.append(f"remove {name}")
        del self.containers[name]

    def read_files(self, container_id, directory, names):
        name = next(n for n, c in self.containers.items() if c.id == container_id)
        return {n: self.volumes[self.specs[name]["volume"]].get(n) for n in names}


def want(namespace: str = "alpha", **kw) -> dict:
    return {
        "namespace": namespace, "key": f"ygw_{namespace}-key", "core_url": "http://core:8000",
        "mail": [], "aliases": [], **kw,
    }  # fmt: skip


def run(docker: FakeDocker, *items: dict) -> list[dict]:
    docker.actions.clear()
    return reconcile(list(items), docker, MANIFEST, "yorath_default")


def test_turning_a_gateway_on_makes_an_internal_network_and_an_unprivileged_container():
    docker = FakeDocker()
    assert run(docker, want()) == [{"namespace": "alpha", "state": "starting"}]
    assert docker.actions == [
        "network yorath_ns_alpha", "create yorath-ns-gw-alpha", "start yorath-ns-gw-alpha",
    ]  # fmt: skip
    spec = docker.specs["yorath-ns-gw-alpha"]
    assert (spec["image"], spec["network"], spec["uplink"], spec["aliases"]) == (
        IMAGE, "yorath_ns_alpha", "yorath_default", ["gateway"],
    )  # fmt: skip
    assert (spec["cap_drop"], spec["security_opt"], spec["mem_limit"]) == (
        ["ALL"], ["no-new-privileges"], "512m",
    )  # fmt: skip
    assert (spec["volume"], spec["volume_dir"]) == ("yorath_ns_alpha_ca", "/ca")
    assert spec["environment"] == {
        "YORATH_GW_NAMESPACE": "alpha", "YORATH_GW_KEY": "ygw_alpha-key",
        "YORATH_GW_CORE_URL": "http://core:8000", "YORATH_GW_MAIL": "", "YORATH_GW_CONFDIR": "/ca",
    }  # fmt: skip
    # the key is in the environment of the container and not in a label anyone can list
    assert "ygw_alpha-key" not in str(spec["labels"])


def test_a_running_gateway_is_left_alone_and_reports_its_certificate():
    docker = FakeDocker()
    run(docker, want())
    assert run(docker, want()) == [{"namespace": "alpha", "state": "starting"}]  # no file yet
    assert docker.actions == []
    docker.volumes["yorath_ns_alpha_ca"]["mitmproxy-ca-cert.pem"] = CA
    docker.volumes["yorath_ns_alpha_ca"]["mitmproxy-ca.pem"] = "-----BEGIN PRIVATE KEY-----"
    assert run(docker, want()) == [{"namespace": "alpha", "state": "running", "ca": CA}]
    assert docker.actions == []  # a change of an HTTP resource never reaches the node service


def test_only_a_change_of_the_mail_ports_restarts_the_gateway():
    docker = FakeDocker()
    run(docker, want())
    mail = want(
        mail=[{"port": 993, "upstream": "tls://imap.example.com:993"}],
        aliases=["mail.alpha.yorath.internal"],
    )
    assert run(docker, mail) == [{"namespace": "alpha", "state": "starting"}]
    assert docker.actions == [
        "remove yorath-ns-gw-alpha", "create yorath-ns-gw-alpha", "start yorath-ns-gw-alpha",
    ]  # fmt: skip
    spec = docker.specs["yorath-ns-gw-alpha"]
    assert spec["environment"]["YORATH_GW_MAIL"] == "993=tls://imap.example.com:993"
    assert spec["aliases"] == ["gateway", "mail.alpha.yorath.internal"]
    run(docker, mail)
    assert docker.actions == []
    assert "yorath_ns_alpha_ca" in docker.volumes  # the certificate survives the restart


def test_turning_a_gateway_off_removes_the_container_and_keeps_the_network_and_certificate():
    docker = FakeDocker()
    run(docker, want("alpha"), want("beta"))
    assert sorted(docker.containers) == ["yorath-ns-gw-alpha", "yorath-ns-gw-beta"]
    assert run(docker, want("beta")) == [{"namespace": "beta", "state": "starting"}]
    assert docker.actions == ["remove yorath-ns-gw-alpha"]
    assert docker.networks == {"yorath_ns_alpha", "yorath_ns_beta"}
    assert "yorath_ns_alpha_ca" in docker.volumes
    # a container of something else is never touched
    docker.containers["yorath-agent-openclaw"] = Container(
        "a1", "yorath-agent-openclaw", {"yorath.connected": "openclaw"}, running=True
    )
    run(docker)
    assert sorted(docker.containers) == ["yorath-agent-openclaw"]


def test_a_stopped_gateway_is_started_again_and_a_missing_image_is_reported():
    docker = FakeDocker()
    run(docker, want())
    docker.containers["yorath-ns-gw-alpha"].running = False
    docker.containers["yorath-ns-gw-alpha"].status = "exited"
    assert run(docker, want())[0]["state"] == "starting"
    assert docker.actions == ["start yorath-ns-gw-alpha"]
    empty = FakeDocker()
    empty.images.clear()
    assert run(empty, want()) == [
        {"namespace": "alpha", "state": "failed", "detail": f"image {IMAGE} is not on the node"}
    ]
    assert empty.actions == []  # nothing is pulled: the image is built with the distribution
