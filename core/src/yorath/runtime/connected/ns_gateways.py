"""Namespace egress gateways on a node (decision 51): the node service brings them to the desired
state of the core, like the containers of connected agents.

For a Namespace whose gateway is on: an internal Docker network ``yorath_ns_<name>`` (no route
outside, no outside DNS), a volume with the root certificate of the Namespace, and one
unprivileged container of the gateway image in that network and in the uplink network. The image
is the one of this distribution and never comes from the core's answer. When the gateway is turned
off the container is removed; the network and the certificate stay, so that the runtime attached
to them needs no new setup when it is turned on again.
"""

import hashlib
import json
import logging
from typing import Any, Protocol

from yorath.distribution.manifest import Manifest
from yorath.runtime.connected.node_agent import Container

log = logging.getLogger("yorath.node_agent")

LABEL = "yorath.ns-gateway"
CONFIG_LABEL = "yorath.ns-gateway.config"
ALIAS = "gateway"  # the name of the gateway inside the Namespace network
CA_DIR = "/ca"
CA_FILE = "mitmproxy-ca-cert.pem"  # the public part only; the key stays in the volume
MEMORY = "512m"


class Docker(Protocol):
    def find(self, name: str) -> Container | None: ...
    def gateways(self) -> list[Container]: ...
    def has_image(self, image: str) -> bool: ...
    def ensure_network(self, name: str) -> None: ...
    def create_gateway(self, spec: dict[str, Any]) -> str: ...
    def start(self, container_id: str) -> None: ...
    def remove(self, container_id: str) -> None: ...
    def read_files(
        self, container_id: str, directory: str, names: list[str]
    ) -> dict[str, str | None]: ...


def network_name(namespace: str) -> str:
    return f"yorath_ns_{namespace}"


def container_name(namespace: str) -> str:
    return f"yorath-ns-gw-{namespace}"


def volume_name(namespace: str) -> str:
    return f"yorath_ns_{namespace}_ca"


def image(manifest: Manifest) -> str:
    return f"yorath-ns-gateway:{manifest.distribution.version}"


def _mail(item: dict[str, Any]) -> str:
    return ",".join(f"{m['port']}={m['upstream']}" for m in item.get("mail", []))


def config_sha(item: dict[str, Any], image_name: str, uplink: str) -> str:
    """What a running container was made from. A change of an HTTP resource is not in it: the
    gateway reads those from the core. A change of the mail ports is: the proxy opens its ports
    when it starts."""
    made_of = {
        "image": image_name, "uplink": uplink, "core_url": item["core_url"],
        "key": hashlib.sha256(item["key"].encode()).hexdigest(), "mail": _mail(item),
        "aliases": sorted(item.get("aliases", [])),
    }  # fmt: skip
    return hashlib.sha256(json.dumps(made_of, sort_keys=True).encode()).hexdigest()[:32]


def spec(item: dict[str, Any], manifest: Manifest, uplink: str) -> dict[str, Any]:
    namespace, image_name = item["namespace"], image(manifest)
    return {
        "name": container_name(namespace),
        "image": image_name,
        "environment": {
            "YORATH_GW_NAMESPACE": namespace,
            "YORATH_GW_KEY": item["key"],
            "YORATH_GW_CORE_URL": item["core_url"],
            "YORATH_GW_MAIL": _mail(item),
            "YORATH_GW_CONFDIR": CA_DIR,
        },
        "labels": {LABEL: namespace, CONFIG_LABEL: config_sha(item, image_name, uplink)},
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges"],
        "mem_limit": MEMORY,
        "volume": volume_name(namespace),
        "volume_dir": CA_DIR,
        "network": network_name(namespace),
        "aliases": [ALIAS, *sorted(item.get("aliases", []))],
        "uplink": uplink,
    }


def reconcile(
    desired: list[dict[str, Any]], docker: Docker, manifest: Manifest, uplink: str
) -> list[dict[str, Any]]:
    """Brings the gateways of the node to the desired state; a report per wanted Namespace."""
    reports: list[dict[str, Any]] = []
    wanted = {item["namespace"] for item in desired}
    for current in docker.gateways():  # turned off, or a Namespace the core no longer knows
        if current.labels.get(LABEL) not in wanted:
            docker.remove(current.id)
    for item in desired:
        namespace = item["namespace"]
        report: dict[str, Any] = {"namespace": namespace}
        try:
            report |= _one(item, docker, manifest, uplink)
        except Exception as exc:  # noqa: BLE001 — a report of the failure, not a dead loop
            log.exception("namespace gateway %s: reconcile failed", namespace)
            report |= {"state": "failed", "detail": str(exc)[:480]}
        reports.append(report)
    return reports


def _one(item: dict[str, Any], docker: Docker, manifest: Manifest, uplink: str) -> dict[str, Any]:
    want = spec(item, manifest, uplink)
    current = docker.find(want["name"])
    if current is not None and current.labels.get(CONFIG_LABEL) != want["labels"][CONFIG_LABEL]:
        docker.remove(current.id)
        current = None
    if current is None:
        if not docker.has_image(want["image"]):
            # never pulled: the image is built with the distribution, a registry has no such one
            return {"state": "failed", "detail": f"image {want['image']} is not on the node"}
        docker.ensure_network(want["network"])
        docker.start(docker.create_gateway(want))
        return {"state": "starting"}
    if not current.running:
        if current.status in ("created", "exited"):
            docker.start(current.id)
            return {"state": "starting", "detail": current.error or None}
        return {"state": "failed", "detail": current.error or "container stopped"}
    ca = docker.read_files(current.id, CA_DIR, [CA_FILE]).get(CA_FILE)
    if not ca:
        return {"state": "starting"}  # the certificate is written on the first start
    return {"state": "running", "ca": ca}
