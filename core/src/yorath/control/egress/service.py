"""Egress Resources, the gateway mode and the token of a Namespace (decision 51).

The ``admin`` of the Namespace manages all of it. A resource is a description: the addresses a
scenario uses, the real address, the authorization scheme and the right ``read | write``; its
secret goes to the secret store under ``egress/resource/<id>`` and is never returned. The runtime
knows one secret, the Namespace token; the gateway replaces it with the secret of the resource.
The gateway itself reads all of this through ``gateway_config`` with its own key, which opens the
settings of one Namespace and nothing else.
"""

import hashlib
import ipaddress
import re
import secrets as random
import uuid
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from importlib import resources as package_files
from typing import Any
from urllib.parse import urlsplit

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.journal import AuditEventType, stage_audit
from yorath.control.model import (
    Access,
    AuthScheme,
    EgressMode,
    EgressProtocol,
    EgressResource,
    Namespace,
    ResourceGroup,
)
from yorath.control.model.egress import (
    MAIL_PROTOCOLS,
    RESOURCE_NAME,
    YORATH_PATHS,
    YORATH_RESOURCE,
)
from yorath.db import utcnow
from yorath.enforcement.secrets import DbSecretStore, SecretStoreUnavailable

RESOURCE_SECRET = "egress/resource/"
TOKEN_SECRET = "egress/token/"
KEY_SECRET = "egress/gateway-key/"
TOKEN_PREFIX = "yns_"
KEY_PREFIX = "ygw_"
PROXY_PORT = 3128  # the HTTP proxy port of every gateway; a mail resource may not take it
INTERNAL_DOMAIN = "yorath.internal"
# ``host``, ``host:port`` or ``.suffix``: lower case, as the gateway compares them
HOST = re.compile(r"^\.?[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?(:[0-9]{1,5})?$")
HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,100}$")
# never a resource and never reachable, whatever the mode: the metadata service of a VPS
NEVER = ipaddress.ip_network("169.254.0.0/16")


class EgressError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def resource_secret(resource_id: uuid.UUID) -> str:
    return f"{RESOURCE_SECRET}{resource_id}"


def token_secret(namespace_id: uuid.UUID) -> str:
    return f"{TOKEN_SECRET}{namespace_id}"


def key_secret(namespace_id: uuid.UUID) -> str:
    return f"{KEY_SECRET}{namespace_id}"


def yorath_host(namespace: str) -> str:
    return f"{YORATH_RESOURCE}.{namespace}.{INTERNAL_DOMAIN}"


# ---- templates ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Template:
    name: str
    title: str
    kind: ResourceGroup
    hosts: tuple[str, ...]


@cache
def templates() -> tuple[Template, ...]:
    text = package_files.files("yorath.control.egress").joinpath("templates.yaml").read_text()
    return tuple(
        Template(t["name"], t["title"], ResourceGroup(t["kind"]), tuple(t["hosts"]))
        for t in yaml.safe_load(text)["templates"]
    )


def template(name: str) -> Template:
    found = next((t for t in templates() if t.name == name), None)
    if found is None:
        raise EgressError(404, "template_not_found", f"no template {name} in the catalog")
    return found


def covers(pattern: str, host: str) -> bool:
    """Whether a resource address covers a called host: exactly, or as a domain suffix."""
    if pattern.startswith("."):
        return host.endswith(pattern) or host == pattern[1:]
    return host == pattern


def template_for(host: str) -> str | None:
    """The template that would open the address: a hint for the admin, not a permission."""
    return next((t.name for t in templates() if any(covers(h, host) for h in t.hosts)), None)


# ---- checks ------------------------------------------------------------------------------------


def _never(host: str) -> bool:
    try:
        return ipaddress.ip_address(host.strip("[]")) in NEVER
    except ValueError:
        return False


def _hosts(hosts: list[str]) -> list[str]:
    out = sorted({h.strip().lower() for h in hosts})
    for host in out:
        if not HOST.match(host):
            raise EgressError(
                422, "invalid", f"{host!r} is not an address: host, host:port, .suffix"
            )
        if _never(host.rsplit(":", 1)[0] if host.count(":") == 1 else host):
            raise EgressError(
                422, "invalid", f"{host} is the metadata address: it is always closed"
            )
    return out


def _upstream(protocol: EgressProtocol, upstream: str | None) -> str | None:
    if protocol in MAIL_PROTOCOLS:
        # ``tls://`` (the default): the real server speaks TLS from the first byte; ``tcp://``:
        # it speaks in the clear. The runtime always speaks TLS to the gateway
        scheme, sep, address = (upstream or "").partition("://")
        if not sep:
            scheme, address = "tls", upstream or ""
        host, _, port = address.rpartition(":")
        if scheme not in ("tls", "tcp") or not host or not port.isdigit():
            raise EgressError(
                422, "invalid", "a mail resource needs the real address: [tls|tcp://]host:port"
            )
        if _never(host):
            raise EgressError(422, "invalid", "the metadata address is always closed")
        return f"{scheme}://{host.lower()}:{int(port)}"
    if upstream is None:
        return None
    url = urlsplit(upstream)
    if url.scheme not in ("http", "https") or not url.hostname or url.query or url.fragment:
        raise EgressError(422, "invalid", "the real address is an http or https URL")
    if _never(url.hostname):
        raise EgressError(422, "invalid", "the metadata address is always closed")
    return upstream.rstrip("/")


def _paths(paths: list[str]) -> list[str]:
    for path in paths:
        if not path.startswith("/"):
            raise EgressError(422, "invalid", f"a path prefix starts with /: {path!r}")
    return sorted(set(paths))


async def _lock(session: AsyncSession, namespace_id: uuid.UUID) -> Namespace:
    """Serializes the changes of one Namespace: the uniqueness of an address is checked in code."""
    row = await session.scalar(
        select(Namespace).where(Namespace.id == namespace_id).with_for_update()
    )
    assert row is not None
    return row


async def in_namespace(session: AsyncSession, namespace_id: uuid.UUID) -> list[EgressResource]:
    return list(
        (
            await session.scalars(
                select(EgressResource)
                .where(EgressResource.namespace_id == namespace_id)
                .order_by(EgressResource.name)
            )
        ).all()
    )


async def by_name(session: AsyncSession, namespace_id: uuid.UUID, name: str) -> EgressResource:
    row = await session.scalar(
        select(EgressResource).where(
            EgressResource.namespace_id == namespace_id, EgressResource.name == name
        )
    )
    if row is None:
        raise EgressError(404, "not_found", f"no resource {name} here")
    return row


async def _free(
    session: AsyncSession, namespace_id: uuid.UUID, hosts: list[str], listen_port: int | None,
    *, but: uuid.UUID | None = None,
) -> None:  # fmt: skip
    for other in await in_namespace(session, namespace_id):
        if other.id == but:
            continue
        taken = sorted(set(hosts) & set(other.hosts))
        if taken:
            raise EgressError(
                409, "conflict", f"address {taken[0]} already belongs to resource {other.name}"
            )
        if listen_port is not None and other.listen_port == listen_port:
            raise EgressError(
                409, "conflict", f"port {listen_port} already belongs to resource {other.name}"
            )


def _details(resource: EgressResource, **extra: Any) -> dict[str, Any]:
    """What the audit keeps of a resource: never the secret."""
    return {
        "resource": resource.name, "resource_id": str(resource.id), "kind": resource.kind.value,
        "protocol": resource.protocol.value, "hosts": list(resource.hosts),
        "upstream": resource.upstream, "access": resource.access.value,
        "auth_scheme": resource.auth_scheme.value, "paths": list(resource.paths),
        "secret_set": resource.secret_ref is not None, **extra,
    }  # fmt: skip


async def _put_secret(session: AsyncSession, secrets: DbSecretStore, name: str, value: str) -> None:
    try:
        await secrets.stage_put(session, name, value)
    except SecretStoreUnavailable as exc:
        raise EgressError(503, "secret_store_unavailable", str(exc)) from exc


def _auth(
    protocol: EgressProtocol, scheme: AuthScheme, header: str | None, has_secret: bool
) -> None:
    if protocol in MAIL_PROTOCOLS:
        if scheme is not AuthScheme.NONE:
            raise EgressError(422, "invalid", "a mail resource has no HTTP authorization scheme")
        return
    if scheme is AuthScheme.NONE and has_secret:
        raise EgressError(422, "invalid", "a secret needs a scheme: bearer, basic or header")
    if scheme is not AuthScheme.NONE and not has_secret:
        raise EgressError(422, "invalid", f"scheme {scheme.value} needs a secret")
    if scheme is AuthScheme.HEADER and not (header and HEADER_NAME.match(header)):
        raise EgressError(422, "invalid", "scheme header needs the header name")


# ---- resources ---------------------------------------------------------------------------------


async def create(
    session: AsyncSession,
    secrets: DbSecretStore,
    namespace_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    *,
    name: str,
    kind: ResourceGroup,
    hosts: list[str],
    access: Access,
    protocol: EgressProtocol = EgressProtocol.HTTP,
    upstream: str | None = None,
    listen_port: int | None = None,
    auth_scheme: AuthScheme = AuthScheme.NONE,
    auth_header: str | None = None,
    auth_prefix: str | None = None,
    secret: str | None = None,
    paths: list[str] | None = None,
    template_name: str | None = None,
    managed: bool = False,
) -> EgressResource:
    """Stages the resource in the caller's transaction."""
    if not re.match(RESOURCE_NAME, name):
        raise EgressError(422, "invalid", "a resource name is a DNS label: a-z, 0-9, -")
    if name == YORATH_RESOURCE and not managed:
        raise EgressError(422, "reserved_name", f"{YORATH_RESOURCE} is the resource Yorath makes")
    await _lock(session, namespace_id)
    if await session.scalar(
        select(EgressResource.id).where(
            EgressResource.namespace_id == namespace_id, EgressResource.name == name
        )
    ):
        raise EgressError(409, "conflict", f"resource {name} already exists here")
    hosts = _hosts(hosts)
    if not hosts:
        raise EgressError(422, "invalid", "a resource needs at least one address")
    mail = protocol in MAIL_PROTOCOLS
    if mail and (listen_port is None or not 1 <= listen_port <= 65535 or listen_port == PROXY_PORT):
        raise EgressError(422, "invalid", f"a mail resource needs a gateway port, not {PROXY_PORT}")
    if not mail and listen_port is not None:
        raise EgressError(422, "invalid", "only a mail resource takes a gateway port")
    _auth(protocol, auth_scheme, auth_header, bool(secret))
    upstream = _upstream(protocol, upstream)
    await _free(session, namespace_id, hosts, listen_port)
    resource = EgressResource(
        namespace_id=namespace_id, name=name, kind=kind, protocol=protocol, hosts=hosts,
        upstream=upstream, listen_port=listen_port, auth_scheme=auth_scheme,
        auth_header=auth_header, auth_prefix=auth_prefix, access=access,
        paths=_paths(paths or []), managed=managed, template=template_name, created_by=actor_id,
    )  # fmt: skip
    session.add(resource)
    await session.flush()
    if secret:
        await _put_secret(session, secrets, resource_secret(resource.id), secret)
        resource.secret_ref = resource_secret(resource.id)
    extra = {"template": template_name} if template_name else {}
    stage_audit(
        session, AuditEventType.EGRESS_RESOURCE_CREATED, namespace_id=namespace_id,
        actor_principal_id=actor_id, details=_details(resource, **extra),
    )  # fmt: skip
    await session.flush()
    return resource


async def create_from_template(
    session: AsyncSession, secrets: DbSecretStore, namespace_id: uuid.UUID,
    actor_id: uuid.UUID | None, template_name: str, name: str | None = None,
) -> EgressResource:  # fmt: skip
    t = template(template_name)
    return await create(
        session, secrets, namespace_id, actor_id, name=name or t.name, kind=t.kind,
        hosts=list(t.hosts), access=Access.READ, template_name=t.name,
    )  # fmt: skip


def _not_managed(resource: EgressResource) -> None:
    if resource.managed:
        raise EgressError(
            403, "forbidden", f"{resource.name} is made by Yorath: it can only be disabled"
        )


async def update(
    session: AsyncSession,
    secrets: DbSecretStore,
    resource: EgressResource,
    actor_id: uuid.UUID | None,
    **changes: Any,
) -> EgressResource:
    """Changes what is given (``None`` leaves a field as it is); checks everything first."""
    _not_managed(resource)
    await _lock(session, resource.namespace_id)
    given = {k: v for k, v in changes.items() if v is not None}
    secret = given.pop("secret", None)
    hosts = _hosts(given["hosts"]) if "hosts" in given else list(resource.hosts)
    if not hosts:
        raise EgressError(422, "invalid", "a resource needs at least one address")
    scheme = given.get("auth_scheme", resource.auth_scheme)
    header = given.get("auth_header", resource.auth_header)
    has_secret = bool(secret) or (
        resource.secret_ref is not None and scheme is not AuthScheme.NONE
    ) or (resource.protocol in MAIL_PROTOCOLS and resource.secret_ref is not None)  # fmt: skip
    _auth(resource.protocol, scheme, header, has_secret)
    upstream = (
        _upstream(resource.protocol, given["upstream"])
        if "upstream" in given
        else resource.upstream
    )
    await _free(session, resource.namespace_id, hosts, resource.listen_port, but=resource.id)
    resource.hosts, resource.upstream = hosts, upstream
    resource.auth_scheme, resource.auth_header = scheme, header
    for field in ("kind", "access", "auth_prefix"):
        if field in given:
            setattr(resource, field, given[field])
    if "paths" in given:
        resource.paths = _paths(given["paths"])
    if secret:
        await _put_secret(session, secrets, resource_secret(resource.id), secret)
        resource.secret_ref = resource_secret(resource.id)
    elif scheme is AuthScheme.NONE and resource.protocol not in MAIL_PROTOCOLS:
        resource.secret_ref = None
    resource.updated_at = utcnow()
    changed = sorted(given) + (["secret"] if secret else [])
    stage_audit(
        session, AuditEventType.EGRESS_RESOURCE_UPDATED, namespace_id=resource.namespace_id,
        actor_principal_id=actor_id, details=_details(resource, changed=changed),
    )  # fmt: skip
    await session.flush()
    return resource


async def set_enabled(
    session: AsyncSession, resource: EgressResource, actor_id: uuid.UUID | None, enabled: bool
) -> EgressResource:
    resource.enabled = enabled
    resource.updated_at = utcnow()
    stage_audit(
        session,
        AuditEventType.EGRESS_RESOURCE_ENABLED if enabled
        else AuditEventType.EGRESS_RESOURCE_DISABLED,
        namespace_id=resource.namespace_id, actor_principal_id=actor_id,
        details=_details(resource),
    )  # fmt: skip
    await session.flush()
    return resource


async def delete(
    session: AsyncSession, secrets: DbSecretStore, resource: EgressResource,
    actor_id: uuid.UUID | None,
) -> None:  # fmt: skip
    _not_managed(resource)
    stage_audit(
        session, AuditEventType.EGRESS_RESOURCE_DELETED, namespace_id=resource.namespace_id,
        actor_principal_id=actor_id, details=_details(resource),
    )  # fmt: skip
    if resource.secret_ref:
        await secrets.stage_delete(session, resource.secret_ref)
    await session.delete(resource)
    await session.flush()


@dataclass
class ResourceView:
    id: uuid.UUID
    name: str
    kind: str
    protocol: str
    hosts: list[str]
    upstream: str | None
    listen_port: int | None
    auth_scheme: str
    auth_header: str | None
    auth_prefix: str | None
    secret_set: bool
    access: str
    paths: list[str]
    managed: bool
    enabled: bool
    template: str | None
    created_at: datetime


def view(resource: EgressResource) -> ResourceView:
    return ResourceView(
        id=resource.id, name=resource.name, kind=resource.kind.value,
        protocol=resource.protocol.value, hosts=list(resource.hosts), upstream=resource.upstream,
        listen_port=resource.listen_port, auth_scheme=resource.auth_scheme.value,
        auth_header=resource.auth_header, auth_prefix=resource.auth_prefix,
        secret_set=resource.secret_ref is not None, access=resource.access.value,
        paths=list(resource.paths), managed=resource.managed, enabled=resource.enabled,
        template=resource.template, created_at=resource.created_at,
    )  # fmt: skip


# ---- status ------------------------------------------------------------------------------------

NETWORK_PREFIX = "yorath_ns_"
GATEWAY_ALIAS = "gateway"  # the name of the gateway inside the Namespace network


@dataclass
class Status:
    mode: str
    open: bool  # mode learn: unknown addresses pass
    state: str  # off | pending | running | …, as the node agent last reported it
    token_set: bool
    ca_ready: bool
    network: str
    proxy: str
    reported_at: datetime | None


def status(namespace: Namespace) -> Status:
    """What a runtime needs to get behind the gateway: the network, the proxy, the certificate."""
    off = namespace.egress_mode is EgressMode.OFF
    return Status(
        mode=namespace.egress_mode.value, open=namespace.egress_mode is EgressMode.LEARN,
        state="off" if off else (namespace.egress_state or "pending"),
        token_set=namespace.egress_token_hash is not None,
        ca_ready=namespace.egress_ca is not None,
        network=f"{NETWORK_PREFIX}{namespace.name}",
        proxy=f"http://{GATEWAY_ALIAS}:{PROXY_PORT}", reported_at=namespace.egress_reported_at,
    )  # fmt: skip


def ca(namespace: Namespace) -> str:
    if namespace.egress_ca is None:
        raise EgressError(404, "ca_not_ready", "the gateway has not started yet: no certificate")
    return namespace.egress_ca


# ---- mode, token, gateway key ------------------------------------------------------------------


async def _ensure_yorath(
    session: AsyncSession, secrets: DbSecretStore, namespace: Namespace, core_url: str
) -> None:
    """The resource through which the runtime reaches the operations API and the models."""
    if await session.scalar(
        select(EgressResource.id).where(
            EgressResource.namespace_id == namespace.id, EgressResource.name == YORATH_RESOURCE
        )
    ):
        return
    await create(
        session, secrets, namespace.id, None, name=YORATH_RESOURCE, kind=ResourceGroup.LOCAL_DATA,
        hosts=[yorath_host(namespace.name)], upstream=core_url, access=Access.WRITE,
        paths=list(YORATH_PATHS), managed=True,
    )  # fmt: skip


async def set_mode(
    session: AsyncSession,
    secrets: DbSecretStore,
    namespace: Namespace,
    actor_id: uuid.UUID | None,
    mode: EgressMode,
    core_url: str,
) -> Namespace:
    """The first turn-on gives the Namespace its gateway key and the ``yorath`` resource."""
    namespace = await _lock(session, namespace.id)
    before = namespace.egress_mode
    if before is mode:
        return namespace
    if mode is not EgressMode.OFF:
        if namespace.egress_key_hash is None:
            key = KEY_PREFIX + random.token_urlsafe(32)
            await _put_secret(session, secrets, key_secret(namespace.id), key)
            namespace.egress_key_hash = sha256(key)
        await _ensure_yorath(session, secrets, namespace, core_url)
    namespace.egress_mode = mode
    stage_audit(
        session, AuditEventType.EGRESS_MODE_CHANGED, namespace_id=namespace.id,
        actor_principal_id=actor_id, details={"from": before.value, "to": mode.value},
    )  # fmt: skip
    await session.flush()
    return namespace


async def rotate_token(
    session: AsyncSession, secrets: DbSecretStore, namespace: Namespace,
    actor_id: uuid.UUID | None,
) -> str:  # fmt: skip
    """A new Namespace token; the value is returned here once and never again."""
    namespace = await _lock(session, namespace.id)
    token = f"{TOKEN_PREFIX}{namespace.name}_{random.token_urlsafe(32)}"
    await _put_secret(session, secrets, token_secret(namespace.id), token)
    first = namespace.egress_token_hash is None
    namespace.egress_token_hash = sha256(token)
    stage_audit(
        session, AuditEventType.EGRESS_TOKEN_ROTATED, namespace_id=namespace.id,
        actor_principal_id=actor_id, details={"first": first},
    )  # fmt: skip
    await session.flush()
    return token
