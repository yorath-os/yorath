"""A real Namespace gateway for the groups: mitmproxy in its own process and environment (the
version of the manifest), the core served over HTTP in the test loop, and "real systems" of a
third party that record what reached them. Only those systems are stubs (R1)."""

import asyncio
import datetime
import ipaddress
import json
import os
import socket
import ssl
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from yorath.distribution.manifest import load_manifest

CORE = Path(__file__).resolve().parents[2]
MANIFEST = load_manifest(CORE.parent / "distribution.yaml")
POLL = "0.3"  # seconds between two requests of a test gateway to the core


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class System:
    """A system of a third party: answers with what it received and remembers it."""

    name: str
    calls: list[dict] = field(default_factory=list)
    sent_at: list[float] = field(default_factory=list)  # when each chunk of /stream left

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        call = {
            "method": scope["method"], "path": scope["path"],
            "query": scope["query_string"].decode(), "headers": headers, "body": body.decode(),
        }  # fmt: skip
        self.calls.append(call)
        if scope["path"].endswith("/stream"):
            await send({
                "type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            })  # fmt: skip
            loop = asyncio.get_running_loop()
            for i in range(3):
                self.sent_at.append(loop.time())
                await send({
                    "type": "http.response.body", "body": f"data: {i}\n\n".encode(),
                    "more_body": True,
                })  # fmt: skip
                await asyncio.sleep(0.4)
            await send({"type": "http.response.body", "body": b""})
            return
        status = 201 if scope["method"] == "POST" else 200
        payload = json.dumps({"system": self.name, **call}).encode()
        await send({
            "type": "http.response.start", "status": status,
            "headers": [(b"content-type", b"application/json"),
                        (b"content-length", str(len(payload)).encode())],
        })  # fmt: skip
        await send({"type": "http.response.body", "body": payload})


@dataclass
class Served:
    port: int
    server: uvicorn.Server
    task: asyncio.Task

    async def stop(self) -> None:
        self.server.should_exit = True
        await self.task


async def serve(app, port: int | None = None, host: str = "127.0.0.1", **tls) -> Served:
    port = port or free_port()
    config = uvicorn.Config(app, host=host, port=port, log_level="warning", lifespan="off", **tls)
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            return Served(port, server, task)
        await asyncio.sleep(0.02)
    raise AssertionError("the test server did not start")


def make_certificates(directory: Path) -> dict[str, str]:
    """A private root and a certificate of ``127.0.0.1`` signed by it: an HTTPS system the gateway
    must verify. Paths: ``ca``, ``cert``, ``key``."""
    now = datetime.datetime.now(datetime.UTC)

    def name(cn: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (
        x509.CertificateBuilder()
        .subject_name(name("test systems root"))
        .issuer_name(name("test systems root"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )  # fmt: skip
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(name("127.0.0.1"))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.DNSName("localhost"),
                ]
            ),
            critical=False,
        )  # fmt: skip
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    paths = {n: str(directory / f"systems-{n}.pem") for n in ("ca", "cert", "key")}
    Path(paths["ca"]).write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    Path(paths["cert"]).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    Path(paths["key"]).write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )  # fmt: skip
    )
    return paths


@dataclass
class Gateway:
    namespace: str
    port: int
    confdir: Path
    process: asyncio.subprocess.Process
    log: Path

    @property
    def ca(self) -> Path:
        return self.confdir / "mitmproxy-ca-cert.pem"

    def client(self, **kw) -> httpx.AsyncClient:
        """A runtime behind this gateway: every request through the proxy, the root of the
        Namespace trusted and nothing else. The default context of Python 3.13+ verifies with
        ``VERIFY_X509_STRICT``, which is what a certificate of the gateway must pass."""
        context = ssl.create_default_context(cafile=str(self.ca))
        assert context.verify_flags & ssl.VERIFY_X509_STRICT
        return httpx.AsyncClient(
            proxy=f"http://127.0.0.1:{self.port}", verify=context, timeout=15, trust_env=False,
            **kw,
        )  # fmt: skip

    async def stop(self) -> None:
        if self.process.returncode is None:
            self.process.terminate()
            await self.process.wait()

    def output(self) -> str:
        return self.log.read_text(errors="replace")[-4000:]


async def start_gateway(
    directory: Path, namespace: str, key: str, core_url: str, *, upstream_ca: str | None = None,
    mail: str = "",
) -> Gateway:  # fmt: skip
    """mitmproxy of the manifest version with the gateway package, as the image runs it."""
    port, confdir = free_port(), directory / f"ca-{namespace}"
    confdir.mkdir(parents=True, exist_ok=True)
    log = directory / f"gateway-{namespace}.log"
    env = {
        "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", str(directory)),
        "PYTHONPATH": str(CORE / "src"), "PYTHONDONTWRITEBYTECODE": "1",
        "YORATH_GW_NAMESPACE": namespace, "YORATH_GW_KEY": key, "YORATH_GW_CORE_URL": core_url,
        "YORATH_GW_PORT": str(port), "YORATH_GW_CONFDIR": str(confdir),
        "YORATH_GW_POLL_SECONDS": POLL, "YORATH_GW_MAIL": mail,
    }  # fmt: skip
    if upstream_ca:
        env["YORATH_GW_UPSTREAM_CA"] = upstream_ca
    with log.open("wb") as out:
        process = await asyncio.create_subprocess_exec(
            "uv", "run", "--no-project", "--python", MANIFEST.namespace_gateway.python.split(":")[1].split("-")[0],
            "--with", f"mitmproxy=={MANIFEST.namespace_gateway.mitmproxy}",
            "python", "-m", "yorath.enforcement.nsgateway",
            env=env, stdout=out, stderr=out, cwd=directory,
        )  # fmt: skip
    gateway = Gateway(namespace, port, confdir, process, log)
    for _ in range(600):  # the first run downloads mitmproxy
        if process.returncode is not None:
            raise AssertionError(f"the gateway exited: {gateway.output()}")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
        except OSError:
            await asyncio.sleep(0.1)
            continue
        if gateway.ca.exists():
            return gateway
        await asyncio.sleep(0.1)
    await gateway.stop()
    raise AssertionError(f"the gateway did not start: {gateway.output()}")


async def until(check, what: str, seconds: float = 10.0):
    """Waits for ``check()`` to return a true value; fails loudly with what was expected (R6)."""
    deadline = asyncio.get_running_loop().time() + seconds
    last = None
    while asyncio.get_running_loop().time() < deadline:
        last = await check()
        if last:
            return last
        await asyncio.sleep(0.1)
    raise AssertionError(f"not within {seconds}s: {what} (last: {last!r})")


# ---- the world of a live gateway -----------------------------------------------------------------


@dataclass
class Live:
    w: object  # NsWorld
    keys: dict[str, str]
    tokens: dict[str, str]
    core: Served
    core_url: str
    systems: dict[str, System]
    ports: dict[str, int]
    gateways: dict[str, Gateway]
    _served: list[Served]

    async def close(self) -> None:
        for gateway in self.gateways.values():
            await gateway.stop()
        for served in [*self._served, self.core]:
            await served.stop()
        await self.w.close()


DESK_HOST = "helpdesk.yorath.internal"
CRM_HOST = "crm.alpha.yorath.internal"


def desk_secret(space: str) -> str:
    return f"{space}-desk-secret-88"


async def live(session, make_app, tmp_path, spaces: tuple[str, ...] = ("alpha",)) -> Live:
    """``alpha`` and ``beta`` with gateways in mode ``enforce``; a running gateway for each of
    ``spaces``. Each Namespace has the resource ``helpdesk`` at the same address, leading to its
    own system over plain HTTP with its own secret; ``alpha`` also has ``crm``, read-only, leading
    to a system over HTTPS."""
    from tests.fixtures.egress import add_resource, gateway_world
    from tests.fixtures.namespaces import ns

    core_port = free_port()
    core_url = f"http://127.0.0.1:{core_port}"
    w, keys, tokens = await gateway_world(
        session, lambda **kw: make_app(**kw, namespace_gateway_core_url=core_url), tmp_path
    )
    core = await serve(w.app, core_port)
    certs = make_certificates(tmp_path)
    systems = {n: System(n) for n in ("alpha-desk", "beta-desk", "crm")}
    served = [
        await serve(systems["alpha-desk"]),
        await serve(systems["beta-desk"]),
        await serve(systems["crm"], ssl_certfile=certs["cert"], ssl_keyfile=certs["key"]),
    ]
    ports = dict(zip(systems, (s.port for s in served), strict=True))
    for space, admin in (("alpha", "alice"), ("beta", "bob")):
        r = await add_resource(
            w.users[admin], space, name="helpdesk", kind="external_service", hosts=[DESK_HOST],
            upstream=f"http://127.0.0.1:{ports[f'{space}-desk']}/desk", auth_scheme="header",
            auth_header="Authorization", auth_prefix="Token token=", secret=desk_secret(space),
            access="write",
        )  # fmt: skip
        assert r.status_code == 201, r.text
    r = await w.users["alice"].patch(
        "/egress/resources/crm", headers=ns("alpha"),
        json={"upstream": f"https://127.0.0.1:{ports['crm']}"},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    gateways = {}
    for space in spaces:
        gateways[space] = await start_gateway(
            tmp_path, space, keys[space], core_url, upstream_ca=certs["ca"]
        )
    out = Live(w, keys, tokens, core, core_url, systems, ports, gateways, served)
    for space, gateway in gateways.items():
        await ready(gateway, tokens[space])
    return out


async def ready(gateway: Gateway, token: str) -> None:
    """Waits until the gateway has its settings: a described resource answers through it."""

    async def check():
        async with gateway.client() as runtime:
            r = await runtime.get(
                f"http://{DESK_HOST}/ready", headers={"Authorization": f"Bearer {token}"}
            )
            return r.status_code == 200

    await until(check, f"gateway {gateway.namespace} has its settings: {gateway.output()}", 30)
