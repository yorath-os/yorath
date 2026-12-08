"""``yorath namespace …`` in the core container: the same operations as the Namespaces page.

root runs the command on the host (``yorath namespace`` in ``yorath.sh``) on behalf of the first
owner, so it may create Namespaces and grant models.
"""

import argparse
import sys
from typing import Any

from sqlalchemy import select

from yorath.control.egress import cli as egress_cli
from yorath.control.egress.cli import add_parser as add_egress_parser
from yorath.control.egress.service import EgressError
from yorath.control.journal import Journal
from yorath.control.model import DataAsset, GrantKind, ModelResource, NamespaceRole, User
from yorath.control.namespaces import service
from yorath.control.namespaces.service import NamespaceError
from yorath.db import make_engine, make_sessions
from yorath.enforcement.namespaces import ALL_ROLES
from yorath.enforcement.secrets import DbSecretStore
from yorath.settings import get_settings


def add_parser(sub: argparse._SubParsersAction) -> None:
    ns = sub.add_parser("namespace", help="Namespaces: create, list, members, grants")
    s = ns.add_subparsers(dest="namespace_cmd", required=True)
    cr = s.add_parser("create", help="a new Namespace with the default policy set")
    cr.add_argument("name", help="a DNS label: a-z, 0-9 and -")
    s.add_parser("list", help="Namespaces with their members")
    mb = s.add_parser("member", help="add a user or set their roles; --remove takes them out")
    mb.add_argument("namespace")
    mb.add_argument("login")
    mb.add_argument(
        "--role", action="append", default=[], choices=sorted(r.value for r in NamespaceRole),
        help="a role; repeat for several, none for a plain member",
    )  # fmt: skip
    mb.add_argument("--remove", action="store_true")
    gr = s.add_parser("grant", help="give a source or a model to another Namespace")
    gr.add_argument("kind", choices=["source", "model"])
    gr.add_argument("resource", help="<namespace>/<source> for a source, the name for a model")
    gr.add_argument("to", help="the Namespace that gets it")
    gr.add_argument(
        "--op", action="append", default=[], help="search, read, query (a source); invoke (a model)"
    )
    gr.add_argument("--revoke", action="store_true", help="revoke the live grant instead")
    add_egress_parser(s)


async def run(a: argparse.Namespace) -> int:
    settings = get_settings()
    engine = make_engine(settings.database_url)
    sessions = make_sessions(engine)
    journal = Journal(sessions)
    try:
        async with sessions() as db:
            owner = await db.scalar(
                select(User).where(User.role == "owner").order_by(User.created_at).limit(1)
            )
            if owner is None:
                print("error: there is no owner yet: finish the setup wizard", file=sys.stderr)
                return 2
            if a.namespace_cmd == "egress":
                secrets = DbSecretStore(sessions, settings.secret_key)
                return await egress_cli.run(db, a, secrets, settings, owner.id)
            if a.namespace_cmd == "create":
                created = await service.create_namespace(db, journal, a.name, actor=owner)
                print(f"{created.name}: created with the default policy set")
            elif a.namespace_cmd == "list":
                for view in await service.visible_namespaces(db, owner):
                    state = "" if view.enabled else " (disabled)"
                    ns = await service.by_name(db, view.name)
                    members = await service.members(db, ns)
                    people = ", ".join(
                        f"{m.login}[{','.join(m.roles) or 'member'}]" for m in members
                    )
                    print(f"{view.name}{state}: {people or 'no members'}")
            elif a.namespace_cmd == "member":
                ns = await service.by_name(db, a.namespace)
                if a.remove:
                    await service.remove_member(db, journal, ns, a.login, actor=owner)
                    print(f"{a.login}: removed from {ns.name}")
                else:
                    row = await service.set_member(db, journal, ns, a.login, a.role, actor=owner)
                    print(f"{a.login} in {ns.name}: {', '.join(row.roles) or 'member'}")
            else:
                return await _grant(db, journal, owner, a)
        return 0
    except (NamespaceError, EgressError) as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
        return 2
    finally:
        await engine.dispose()


class _OwnerIn:
    """The owner acting inside one Namespace, as the API scope does."""

    def __init__(self, user: User, namespace_id) -> None:
        self.user, self.namespace_id, self.roles = user, namespace_id, ALL_ROLES

    def has(self, *roles: str) -> bool:
        return True

    def audit_fields(self) -> dict:
        return {"namespace_id": self.namespace_id, "actor_principal_id": self.user.id}


async def _grant(db, journal: Journal, owner: User, a: argparse.Namespace) -> int:
    scope: Any
    if a.kind == "source":
        ns_name, _, asset_name = a.resource.partition("/")
        source_ns = await service.by_name(db, ns_name)
        resource_id = await db.scalar(
            select(DataAsset.id).where(
                DataAsset.namespace_id == source_ns.id, DataAsset.name == asset_name
            )
        )
        kind, scope = GrantKind.DATA_ASSET, _OwnerIn(owner, source_ns.id)
    else:
        resource_id = await db.scalar(
            select(ModelResource.id).where(ModelResource.name == a.resource)
        )
        kind, scope = GrantKind.MODEL_RESOURCE, service.InstallationScope(owner)
    if resource_id is None:
        raise NamespaceError(404, "not_found", f"{a.resource} not found")
    if a.revoke:
        target = await service.by_name(db, a.to)
        live = next(
            (
                g
                for g in await service.grants_of(db, target.id)
                if g.resource_id == resource_id
                and g.revoked_at is None
                and g.to_namespace == target.name
            ),
            None,
        )
        if live is None:
            raise NamespaceError(404, "grant_not_found", f"{a.to} has no live grant of it")
        revoke_scope = scope if kind is GrantKind.DATA_ASSET else _OwnerIn(owner, target.id)
        await service.revoke(db, journal, revoke_scope, live.id)
        print(f"{a.resource} → {a.to}: revoked")
        return 0
    row = await service.grant(db, journal, scope, kind, resource_id, a.to, a.op)
    print(f"{a.resource} → {a.to}: {', '.join(row.operations)}")
    return 0
