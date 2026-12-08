"""``yorath deploy …`` in the core container: the same operations as the Deployments API, on behalf
of the first owner (root runs it on the host through ``yorath.sh``).

A Deployment is named by its agent and Namespace: there is one per pair. ``--bind slot=a,b``
binds a slot; a source of another Namespace granted to this one is ``<namespace>/<source>``.
"""

import argparse
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.agents.loader import EXTERNAL_RUNTIMES
from yorath.control.deployments import keys, service
from yorath.control.model import (
    DEFAULT_NAMESPACE,
    Agent,
    AgentRevision,
    DataAsset,
    DataClass,
    Deployment,
    Namespace,
    RevisionPolicy,
    RuntimeType,
    User,
)
from yorath.db import make_engine, make_sessions
from yorath.settings import get_settings


def add_parser(sub: argparse._SubParsersAction) -> None:
    dp = sub.add_parser("deploy", help="Deployments: an agent in a Namespace with its bindings")
    s = dp.add_subparsers(dest="deploy_cmd", required=True)
    for name, text in (
        ("create", "a draft Deployment with its slot bindings"),
        ("bind", "replace the bindings of the named slots"),
        ("check", "the activation check, without changing anything"),
        ("activate", "activate when the check is empty"),
        ("disable", "stop starting new Executions"),
    ):
        p = s.add_parser(name, help=text)
        p.add_argument("agent")
        p.add_argument("--namespace", "-n", default=DEFAULT_NAMESPACE)
        if name in ("create", "bind"):
            p.add_argument(
                "--bind", action="append", default=[], metavar="SLOT=REF[,REF]",
                help="a source, model, agent or tool by name; repeat for several slots",
            )  # fmt: skip
        if name == "create":
            p.add_argument("--pinned", action="store_true", help="revision_policy: pinned")
    ls = s.add_parser("list", help="Deployments with their status and bindings")
    ls.add_argument("--namespace", "-n", default=None, help="one Namespace (default: all)")
    ec = s.add_parser("external-class", help="the class ceiling of an agent on Dify or external")
    ec.add_argument("agent")
    ec.add_argument("data_class", choices=[c.value for c in DataClass])
    ec.add_argument("--namespace", "-n", default=DEFAULT_NAMESPACE)
    kp = s.add_parser("key", help="Deployment keys of an external workflow (decision 50)")
    k = kp.add_subparsers(dest="key_cmd", required=True)
    for name, text in (
        ("create", "a new key: its value is printed once"),
        ("list", "prefix, expiry, last call and its address"),
        ("revoke", "the next call with the key is refused"),
    ):
        p = k.add_parser(name, help=text)
        p.add_argument("agent")
        p.add_argument("--namespace", "-n", default=DEFAULT_NAMESPACE)
        if name == "create":
            p.add_argument("--expires-days", type=int, default=None, help="optional expiry")
        if name == "revoke":
            p.add_argument("prefix", help="the prefix the list shows")
    rp = sub.add_parser("runtime", help="runtimes and the class ceiling of external ones (owner)")
    r = rp.add_subparsers(dest="runtime_cmd", required=True)
    r.add_parser("list", help="runtimes with the ceiling of the external ones")
    rc = r.add_parser("ceiling", help="the highest class dify or external may receive")
    rc.add_argument("name", choices=["dify", "external"])
    rc.add_argument("data_class", choices=[c.value for c in DataClass])


def parse_bindings(items: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in items:
        slot, sep, refs = item.partition("=")
        if not sep or not slot:
            raise service.DeploymentError(2, "bad_binding", f"--bind {item}: expected SLOT=REF")
        out[slot.strip()] = [r.strip() for r in refs.split(",") if r.strip()]
    return out


async def _granted_ids(session: AsyncSession, bindings: dict[str, list[str]]) -> dict:
    """``<namespace>/<source>`` → the source id: how a granted source is bound from the CLI."""
    out: dict[str, list[str]] = {}
    for slot, refs in bindings.items():
        resolved = []
        for ref in refs:
            space, sep, name = ref.partition("/")
            found = None
            if sep and not ref.startswith(("local/", "openrouter/")):
                found = await session.scalar(
                    select(DataAsset.id)
                    .join(Namespace, Namespace.id == DataAsset.namespace_id)
                    .where(Namespace.name == space, DataAsset.name == name)
                )
            resolved.append(str(found) if found else ref)
        out[slot] = resolved
    return out


async def _deployment(session: AsyncSession, agent: str, namespace: Namespace) -> Deployment:
    row = await session.scalar(select(Agent).where(Agent.name == agent))
    found = await service.deployment_of(session, row.id, namespace.id) if row else None
    if found is None:
        raise service.DeploymentError(
            404, "deployment_not_found", f"{agent} has no Deployment in {namespace.name}"
        )
    return found


def _print(view: service.DeploymentView) -> None:
    bound = "; ".join(f"{s} → {', '.join(r)}" for s, r in sorted(view.bindings.items())) or "—"
    print(
        f"{view.namespace}/{view.agent}: {view.status}, revision {view.revision_no} "
        f"({view.revision_policy}), {bound}"
    )
    for p in view.problems:
        print(f"  slot {p['slot']}: {p['code']}: {p['detail']}")


async def _runtime(db: AsyncSession, a: argparse.Namespace, owner: User | None) -> int:
    from yorath.control.deployments import external
    from yorath.control.journal import AuditEventType, stage_audit

    if a.runtime_cmd == "ceiling":
        row = await db.scalar(select(RuntimeType).where(RuntimeType.name == a.name))
        assert row is not None  # created by migration 0011
        before = row.max_data_class
        row.max_data_class = DataClass(a.data_class)
        stage_audit(
            db, AuditEventType.RUNTIME_UPDATED, actor_principal_id=owner.id if owner else None,
            details={"runtime": a.name, "before": before.value if before else None,
                     "after": a.data_class},
        )  # fmt: skip
        await db.commit()
        await service.recheck(db)
    for rt in (await db.scalars(select(RuntimeType).order_by(RuntimeType.name))).all():
        outside = rt.name in EXTERNAL_RUNTIMES
        ceiling = (await external.runtime_type_ceiling(db, rt.name)).value if outside else "-"
        print(f"{rt.name}: {rt.display_name}, ceiling {ceiling}")
    return 0


async def _keys(db: AsyncSession, a: argparse.Namespace, d: Deployment, owner: User | None) -> int:
    from datetime import timedelta

    from yorath.db import utcnow

    if a.key_cmd == "create":
        expires = utcnow() + timedelta(days=a.expires_days) if a.expires_days else None
        _, token = await keys.issue(db, d, owner.id if owner else None, expires_at=expires)
        await db.commit()
        print(token)
        print("the key is shown once: put it into the workflow now", file=sys.stderr)
        return 0
    rows = await keys.keys_of(db, d)
    if a.key_cmd == "revoke":
        found = [k for k in rows if k.prefix == a.prefix and keys.is_live(k)]
        if not found:
            raise service.DeploymentError(404, "key_not_found", f"no live key {a.prefix}")
        await keys.revoke(db, d, found[0], owner.id if owner else None)
        await db.commit()
        rows = await keys.keys_of(db, d)
    for k in rows:
        state = "live" if keys.is_live(k) else "revoked" if k.revoked_at else "expired"
        last = k.last_used_at.isoformat() if k.last_used_at else "never"
        expiry = f", expires {k.expires_at.isoformat()}" if k.expires_at else ""
        source = f" from {k.last_used_from}" if k.last_used_from else ""
        print(f"{k.prefix}…: {state}{expiry}, last call {last}{source}")
    return 0


async def run(a: argparse.Namespace) -> int:
    engine = make_engine(get_settings().database_url)
    try:
        async with make_sessions(engine)() as db:
            owner = await db.scalar(
                select(User).where(User.role == "owner").order_by(User.created_at).limit(1)
            )
            if a.cmd == "runtime":
                return await _runtime(db, a, owner)
            if a.deploy_cmd == "list":
                query = select(Deployment).order_by(Deployment.created_at)
                if a.namespace:
                    query = query.join(Namespace, Namespace.id == Deployment.namespace_id).where(
                        Namespace.name == a.namespace
                    )
                for d in (await db.scalars(query)).all():
                    _print(await service.view(db, d))
                return 0
            namespace = await db.scalar(select(Namespace).where(Namespace.name == a.namespace))
            if namespace is None:
                print(f"error: no Namespace {a.namespace}", file=sys.stderr)
                return 2
            actor = owner.id if owner else None
            if a.deploy_cmd == "create":
                bindings = await _granted_ids(db, parse_bindings(a.bind))
                policy = RevisionPolicy.PINNED if a.pinned else RevisionPolicy.LATEST
                d = await service.create(
                    db, namespace.id, actor, a.agent, bindings, revision_policy=policy
                )
            else:
                d = await _deployment(db, a.agent, namespace)
                if a.deploy_cmd == "key":
                    return await _keys(db, a, d, owner)
                if a.deploy_cmd == "external-class":
                    await service.set_external_class(db, d, actor, DataClass(a.data_class))
                elif a.deploy_cmd == "bind":
                    bindings = await _granted_ids(db, parse_bindings(a.bind))
                    await service.set_bindings(db, d, actor, bindings)
                elif a.deploy_cmd == "activate":
                    try:
                        await service.activate(db, d, actor)
                    except service.DeploymentError:
                        await db.commit()
                        _print(await service.view(db, d))
                        print(
                            "error (check_failed): the Deployment stays as it was", file=sys.stderr
                        )
                        return 1
                elif a.deploy_cmd == "disable":
                    await service.disable(db, d, actor)
                elif a.deploy_cmd == "check":
                    revision = await db.get(AgentRevision, d.agent_revision_id)
                    assert revision is not None
                    problems = await service.check(
                        db, d, service.card_of(revision), revision.revision_no
                    )
                    for p in problems:
                        print(f"slot {p.slot}: {p.code}: {p.detail}")
                    print("check: ok" if not problems else f"check: {len(problems)} problem(s)")
                    return 0 if not problems else 1
            await db.commit()
            if a.deploy_cmd == "activate":
                await service.recheck(db, namespace.id)
            _print(await service.view(db, d))
            return 0
    except service.DeploymentError as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
        return 2
    finally:
        await engine.dispose()
