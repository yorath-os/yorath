"""``yorath namespace egress …`` in the core container: the gateway of a Namespace (decision 51).

The same operations as the ``/egress`` API, on behalf of the first owner. A secret is read from
stdin (``--secret-stdin``), never from the command line. ``yorath egress`` on the host is another
thing: the node proxy (decision 36).
"""

import argparse
import sys

from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.egress import gateway, service
from yorath.control.model import (
    DEFAULT_NAMESPACE,
    Access,
    AuthScheme,
    EgressMode,
    EgressProtocol,
    Namespace,
    ResourceGroup,
)
from yorath.enforcement.secrets import DbSecretStore
from yorath.settings import Settings


def _ns(p: argparse.ArgumentParser) -> None:
    p.add_argument("--namespace", "-n", default=DEFAULT_NAMESPACE)


def _values(enum) -> list[str]:
    return [m.value for m in enum]


def add_parser(sub: argparse._SubParsersAction) -> None:
    eg = sub.add_parser("egress", help="the egress gateway of a Namespace: mode, token, resources")
    s = eg.add_subparsers(dest="egress_cmd", required=True)
    mode = s.add_parser("mode", help="show or set the mode: off, enforce, learn")
    mode.add_argument("mode", nargs="?", choices=_values(EgressMode))
    _ns(mode)
    _ns(s.add_parser("token", help="issue a new Namespace token; the value is printed once"))
    _ns(s.add_parser("ca", help="print the root certificate of the gateway (PEM)"))
    _ns(s.add_parser("status", help="the gateway state and what a runtime needs to use it"))

    rp = s.add_parser("resource", help="Egress Resources: what the runtime may reach")
    r = rp.add_subparsers(dest="resource_cmd", required=True)
    _ns(r.add_parser("list", help="resources of the Namespace"))
    for name in ("add", "update"):
        p = r.add_parser(name, help=f"{name} a resource")
        p.add_argument("name")
        p.add_argument("--host", action="append", help="host, host:port or .suffix; repeatable")
        p.add_argument("--upstream", help="the real address: a URL, or host:port for mail")
        p.add_argument("--access", choices=_values(Access))
        p.add_argument("--kind", choices=_values(ResourceGroup))
        p.add_argument("--auth", choices=_values(AuthScheme), help="how the secret is sent")
        p.add_argument("--header", help="the header of scheme header")
        p.add_argument("--prefix", help="text before the secret in the header")
        p.add_argument("--path", action="append", help="an open path prefix; repeatable")
        p.add_argument("--secret-stdin", action="store_true", help="read the secret from stdin")
        if name == "add":
            p.add_argument("--protocol", choices=_values(EgressProtocol), default="http")
            p.add_argument("--port", type=int, help="the gateway port of a mail resource")
        _ns(p)
    for name in ("disable", "enable", "rm"):
        p = r.add_parser(name, help=f"{name} a resource")
        p.add_argument("name")
        _ns(p)

    qp = s.add_parser("request", help="addresses the runtime asked for and no resource describes")
    q = qp.add_subparsers(dest="request_cmd", required=True)
    _ns(q.add_parser("list", help="resource requests of the Namespace"))
    ok = q.add_parser("approve", help="make a resource of a requested address")
    ok.add_argument("address", help="host or host:port, as the list shows it")
    ok.add_argument("--name", required=True, help="the name of the new resource")
    ok.add_argument("--access", required=True, choices=_values(Access))
    ok.add_argument("--kind", choices=_values(ResourceGroup))
    ok.add_argument("--upstream")
    ok.add_argument("--auth", choices=_values(AuthScheme))
    ok.add_argument("--header")
    ok.add_argument("--prefix")
    ok.add_argument("--secret-stdin", action="store_true", help="read the secret from stdin")
    _ns(ok)
    no = q.add_parser("dismiss", help="keep an address closed and stop asking")
    no.add_argument("address")
    _ns(no)

    tp = s.add_parser("template", help="the catalog of checked addresses")
    t = tp.add_subparsers(dest="template_cmd", required=True)
    t.add_parser("list", help="templates of the catalog")
    ap = t.add_parser("apply", help="make a read-only resource of a template")
    ap.add_argument("template")
    ap.add_argument("--name", help="another name for the resource")
    _ns(ap)


def _print(view: service.ResourceView) -> None:
    flags = [view.access, view.kind]
    if view.auth_scheme != "none" or view.secret_set:
        flags.append(f"{view.auth_scheme}, secret set" if view.secret_set else view.auth_scheme)
    if view.listen_port:
        flags.append(f"{view.protocol} on gateway port {view.listen_port}")
    if view.paths:
        flags.append("paths " + " ".join(view.paths))
    if view.managed:
        flags.append("made by Yorath")
    if not view.enabled:
        flags.append("disabled")
    target = f" → {view.upstream}" if view.upstream else ""
    print(f"{view.name}: {', '.join(view.hosts)}{target} ({'; '.join(flags)})")


async def _resource(
    db: AsyncSession, a: argparse.Namespace, secrets: DbSecretStore, ns: Namespace, actor
) -> int:
    if a.resource_cmd == "list":
        for row in await service.in_namespace(db, ns.id):
            _print(service.view(row))
        return 0
    if a.resource_cmd == "add":
        if not a.access or not a.host:
            raise service.EgressError(422, "invalid", "--host and --access are required")
        secret = sys.stdin.read().strip() if a.secret_stdin else None
        row = await service.create(
            db, secrets, ns.id, actor, name=a.name,
            kind=ResourceGroup(a.kind or ResourceGroup.EXTERNAL_SERVICE.value), hosts=a.host,
            access=Access(a.access), protocol=EgressProtocol(a.protocol), upstream=a.upstream,
            listen_port=a.port, auth_scheme=AuthScheme(a.auth or "none"), auth_header=a.header,
            auth_prefix=a.prefix, secret=secret or None, paths=a.path or [],
        )  # fmt: skip
    else:
        row = await service.by_name(db, ns.id, a.name)
        if a.resource_cmd == "update":
            secret = sys.stdin.read().strip() if a.secret_stdin else None
            await service.update(
                db, secrets, row, actor, hosts=a.host, upstream=a.upstream,
                access=Access(a.access) if a.access else None,
                kind=ResourceGroup(a.kind) if a.kind else None,
                auth_scheme=AuthScheme(a.auth) if a.auth else None, auth_header=a.header,
                auth_prefix=a.prefix, paths=a.path, secret=secret or None,
            )  # fmt: skip
        elif a.resource_cmd == "rm":
            await service.delete(db, secrets, row, actor)
            await db.commit()
            print(f"{a.name}: removed from {ns.name}")
            return 0
        else:
            await service.set_enabled(db, row, actor, a.resource_cmd == "enable")
    await db.commit()
    _print(service.view(row))
    return 0


def _shown(view: gateway.RequestView) -> str:
    return view.host if view.port in (80, 443) else f"{view.host}:{view.port}"


async def _request(
    db: AsyncSession, a: argparse.Namespace, secrets: DbSecretStore, ns: Namespace, actor
) -> int:
    views = await gateway.requests_of(db, ns.id)
    if a.request_cmd == "list":
        for v in views:
            hint = f", template {v.template}" if v.template and v.state != "approved" else ""
            made = f" → {v.resource}" if v.resource else ""
            print(f"{_shown(v)}: {v.state}{made}, {v.hits} calls{hint}")
        return 0
    found = next((v for v in views if _shown(v) == a.address), None)
    if found is None:
        raise service.EgressError(404, "not_found", f"no request for {a.address} in {ns.name}")
    row = await gateway.request_by_id(db, ns.id, found.id)
    if a.request_cmd == "dismiss":
        await gateway.dismiss(db, row, actor)
        await db.commit()
        print(f"{a.address}: dismissed, stays closed")
        return 0
    secret = sys.stdin.read().strip() if a.secret_stdin else None
    resource = await gateway.approve(
        db, secrets, row, actor, name=a.name, access=Access(a.access),
        kind=ResourceGroup(a.kind or ResourceGroup.EXTERNAL_SERVICE.value), upstream=a.upstream,
        auth_scheme=AuthScheme(a.auth or "none"), auth_header=a.header, auth_prefix=a.prefix,
        secret=secret or None,
    )  # fmt: skip
    await db.commit()
    _print(service.view(resource))
    return 0


async def run(
    db: AsyncSession, a: argparse.Namespace, secrets: DbSecretStore, settings: Settings, actor
) -> int:
    """Raises ``EgressError``; the caller prints it."""
    if a.egress_cmd == "template" and a.template_cmd == "list":
        for t in service.templates():
            print(f"{t.name}: {t.title} — {', '.join(t.hosts)} (read)")
        return 0
    from yorath.control.namespaces.service import by_name

    ns = await by_name(db, a.namespace)
    if a.egress_cmd == "mode":
        if a.mode is not None:
            ns = await service.set_mode(
                db, secrets, ns, actor, EgressMode(a.mode), settings.namespace_gateway_core_url
            )
            await db.commit()
        note = (
            " (open: unknown addresses pass and are recorded)" if ns.egress_mode == "learn" else ""
        )
        print(f"{ns.name}: {ns.egress_mode.value}{note}")
        if a.mode in ("enforce", "learn"):
            print(
                "the keys of this Namespace (Deployment keys, API keys) now work only through "
                "its gateway: a direct call is refused with gateway_required"
            )
    elif a.egress_cmd == "token":
        token = await service.rotate_token(db, secrets, ns, actor)
        await db.commit()
        print(token)
        print("shown once: put it into the runtime now; the previous token no longer works",
              file=sys.stderr)  # fmt: skip
    elif a.egress_cmd == "ca":
        print(service.ca(ns), end="")
    elif a.egress_cmd == "status":
        st = service.status(ns)
        print(f"{ns.name}: mode {st.mode}, gateway {st.state}")
        print(
            f"  token: {'issued' if st.token_set else 'not issued (yorath namespace egress token)'}"
        )
        print(f"  network: {st.network}")
        print(f"  HTTPS_PROXY={st.proxy} HTTP_PROXY={st.proxy}")
        print(f"  certificate: {'yorath namespace egress ca' if st.ca_ready else 'not ready'}")
    elif a.egress_cmd == "resource":
        return await _resource(db, a, secrets, ns, actor)
    elif a.egress_cmd == "request":
        return await _request(db, a, secrets, ns, actor)
    else:
        row = await service.create_from_template(db, secrets, ns.id, actor, a.template, a.name)
        await db.commit()
        _print(service.view(row))
    return 0
