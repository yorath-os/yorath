"""Egress Resources, the gateway mode and the Namespace token on a live database (decision 51):
the admin of a Namespace describes what its runtime may reach, a secret never comes back, another
Namespace sees nothing, and the ``yorath`` resource appears with the gateway."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.fixtures.egress import CRM, add_resource, audit_of, set_mode
from tests.fixtures.namespaces import build, ns
from yorath.control.journal import AuditEventType

pytestmark = pytest.mark.group
CORE = Path(__file__).resolve().parents[2]
SECRET = CRM["secret"]


@pytest.mark.covers("INV-EGR-2")
async def test_admin_creates_a_resource_and_the_secret_never_comes_back(
    make_app, session, tmp_path
):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    r = await add_resource(alice, "alpha", **CRM)
    assert r.status_code == 201, r.text
    listed = (await alice.get("/egress/resources", headers=ns("alpha"))).json()
    assert [
        (x["name"], x["hosts"], x["upstream"], x["access"], x["auth_scheme"], x["secret_set"])
        for x in listed
    ] == [("crm", ["crm.alpha.yorath.internal"], "https://crm.example.com", "read", "bearer", True)]
    assert SECRET not in r.text and SECRET not in str(listed)
    # the secret is in no column of the table: only the reference to the store
    row = (await session.execute(text("SELECT * FROM egress_resources"))).one()
    assert SECRET not in str(tuple(row))
    assert row.secret_ref == f"egress/resource/{row.id}"
    assert await w.app.state.secrets.get(row.secret_ref) == SECRET
    created = await audit_of(session, AuditEventType.EGRESS_RESOURCE_CREATED)
    assert [(e.details["resource"], e.details["secret_set"], e.namespace_id) for e in created] == [
        ("crm", True, w.namespaces["alpha"])
    ]
    assert SECRET not in str(created[0].details)
    await w.close()


@pytest.mark.covers("INV-EGR-7")
async def test_a_resource_of_another_namespace_answers_like_a_missing_one(
    make_app, session, tmp_path
):
    w = await build(session, make_app, tmp_path)
    assert (await add_resource(w.users["alice"], "alpha", **CRM)).status_code == 201
    bob = w.users["bob"]
    foreign = await bob.get("/egress/resources/crm", headers=ns("beta"))
    missing = await bob.get("/egress/resources/nope", headers=ns("beta"))
    assert (foreign.status_code, foreign.json()["detail"]["code"]) == (404, "not_found")
    assert (missing.status_code, missing.json()["detail"]["code"]) == (404, "not_found")
    assert (await bob.get("/egress/resources", headers=ns("beta"))).json() == []
    # and the Namespace itself is closed to a user who is not its member
    assert (await bob.get("/egress/resources", headers=ns("alpha"))).status_code == 403
    # the anchor: the admin of alpha does get it
    own = await w.users["alice"].get("/egress/resources/crm", headers=ns("alpha"))
    assert (own.status_code, own.json()["name"]) == (200, "crm")
    await w.close()


async def test_an_address_belongs_to_one_resource_of_the_namespace(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    assert (await add_resource(alice, "alpha", **CRM)).status_code == 201
    r = await add_resource(alice, "alpha", **{**CRM, "name": "crm-copy"})
    assert r.status_code == 409
    assert r.json()["detail"] == {
        "code": "conflict",
        "message": "address crm.alpha.yorath.internal already belongs to resource crm",
    }
    same_name = await add_resource(alice, "alpha", **{**CRM, "hosts": ["other.example.com"]})
    assert (same_name.status_code, same_name.json()["detail"]["code"]) == (409, "conflict")
    # the same address in another Namespace is another resource
    assert (await add_resource(w.users["bob"], "beta", **CRM)).status_code == 201
    names = (
        await session.scalars(text("SELECT name FROM egress_resources ORDER BY namespace_id"))
    ).all()
    assert sorted(names) == ["crm", "crm"]
    await w.close()


@pytest.mark.covers("INV-EGR-7")
async def test_a_member_without_the_admin_role_manages_nothing(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    eve = w.users["eve"]  # an editor of alpha
    r = await add_resource(eve, "alpha", **CRM)
    assert (r.status_code, r.json()["detail"]) == (403, "forbidden")
    assert (await set_mode(eve, "alpha", "learn")).status_code == 403
    assert (await eve.post("/egress/token", headers=ns("alpha"))).status_code == 403
    assert (await eve.get("/egress/resources", headers=ns("alpha"))).status_code == 403
    assert await session.scalar(text("SELECT count(*) FROM egress_resources")) == 0
    # the anchor: the same request of the admin is carried out
    assert (await add_resource(w.users["alice"], "alpha", **CRM)).status_code == 201
    assert await session.scalar(text("SELECT count(*) FROM egress_resources")) == 1
    await w.close()


@pytest.mark.parametrize(
    "change",
    [
        {"upstream": "http://169.254.169.254"},
        {"hosts": ["169.254.169.254"]},
        {"upstream": "ftp://crm.example.com"},
        {"hosts": ["CRM example.com"]},
        {"auth_scheme": "none"},  # a secret without a scheme would never be used
        {"secret": None},  # a scheme without a secret
        {"paths": ["api/"]},
        {"listen_port": 993},  # only mail takes a gateway port
        {"name": "yorath"},
    ],
)
async def test_a_wrong_description_is_refused_and_nothing_is_created(
    make_app, session, tmp_path, change
):
    w = await build(session, make_app, tmp_path)
    r = await add_resource(w.users["alice"], "alpha", **{**CRM, **change})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] in ("invalid", "reserved_name")
    assert await session.scalar(text("SELECT count(*) FROM egress_resources")) == 0
    assert (
        await session.scalar(text("SELECT count(*) FROM secrets WHERE name LIKE 'egress/%'")) == 0
    )
    await w.close()


async def test_update_disable_and_delete(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    assert (await add_resource(alice, "alpha", **CRM)).status_code == 201
    r = await alice.patch(
        "/egress/resources/crm", headers=ns("alpha"),
        json={"access": "write", "secret": "crm-new-secret-77", "paths": ["/api/"]},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    assert (r.json()["access"], r.json()["paths"], r.json()["secret_set"]) == (
        "write", ["/api/"], True,
    )  # fmt: skip
    assert "crm-new-secret-77" not in r.text
    ref = await session.scalar(text("SELECT secret_ref FROM egress_resources"))
    assert await w.app.state.secrets.get(ref) == "crm-new-secret-77"
    updated = await audit_of(session, AuditEventType.EGRESS_RESOURCE_UPDATED)
    assert [e.details["changed"] for e in updated] == [["access", "paths", "secret"]]
    assert "crm-new-secret-77" not in str(updated[0].details)

    off = await alice.put(
        "/egress/resources/crm/enabled", headers=ns("alpha"), json={"enabled": False}
    )
    assert (off.status_code, off.json()["enabled"]) == (200, False)
    assert len(await audit_of(session, AuditEventType.EGRESS_RESOURCE_DISABLED)) == 1

    gone = await alice.delete("/egress/resources/crm", headers=ns("alpha"))
    assert gone.status_code == 204
    assert await session.scalar(text("SELECT count(*) FROM egress_resources")) == 0
    assert await w.app.state.secrets.get(ref) is None  # the secret goes with the resource
    assert [e.details["resource"] for e in await audit_of(
        session, AuditEventType.EGRESS_RESOURCE_DELETED
    )] == ["crm"]  # fmt: skip
    await w.close()


# ---- mode and the yorath resource ----------------------------------------------------------------


async def test_the_first_turn_on_gives_the_yorath_resource_once(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    assert (await alice.get("/egress/mode", headers=ns("alpha"))).json() == {
        "mode": "off", "token_set": False, "open": False,
    }  # fmt: skip
    r = await set_mode(alice, "alpha", "enforce")
    assert (r.status_code, r.json()["mode"], r.json()["open"]) == (200, "enforce", False)
    listed = (await alice.get("/egress/resources", headers=ns("alpha"))).json()
    assert [
        (x["name"], x["hosts"], x["upstream"], x["paths"], x["access"], x["managed"],
         x["secret_set"], x["kind"])
        for x in listed
    ] == [
        ("yorath", ["yorath.alpha.yorath.internal"], "http://core:8000", ["/api/v1/", "/v1/"],
         "write", True, False, "local_data")
    ]  # fmt: skip
    assert (await set_mode(alice, "alpha", "off")).json()["mode"] == "off"
    learn = await set_mode(alice, "alpha", "learn")
    assert (learn.json()["mode"], learn.json()["open"]) == ("learn", True)
    assert await session.scalar(text("SELECT count(*) FROM egress_resources")) == 1
    changed = await audit_of(session, AuditEventType.EGRESS_MODE_CHANGED)
    assert [(e.details["from"], e.details["to"]) for e in changed] == [
        ("off", "enforce"), ("enforce", "off"), ("off", "learn"),
    ]  # fmt: skip
    # beta is untouched
    assert (await w.users["bob"].get("/egress/mode", headers=ns("beta"))).json()["mode"] == "off"
    await w.close()


async def test_the_yorath_resource_is_disabled_but_never_changed_or_removed(
    make_app, session, tmp_path
):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    assert (await set_mode(alice, "alpha", "enforce")).status_code == 200
    patched = await alice.patch(
        "/egress/resources/yorath", headers=ns("alpha"), json={"upstream": "http://evil:8000"}
    )
    assert (patched.status_code, patched.json()["detail"]["code"]) == (403, "forbidden")
    removed = await alice.delete("/egress/resources/yorath", headers=ns("alpha"))
    assert (removed.status_code, removed.json()["detail"]["code"]) == (403, "forbidden")
    row = (await session.execute(text("SELECT upstream, enabled FROM egress_resources"))).one()
    assert tuple(row) == ("http://core:8000", True)
    off = await alice.put(
        "/egress/resources/yorath/enabled", headers=ns("alpha"), json={"enabled": False}
    )
    assert (off.status_code, off.json()["enabled"]) == (200, False)
    await w.close()


# ---- token ---------------------------------------------------------------------------------------


async def test_the_token_value_is_given_once_and_a_new_one_replaces_it(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    first = await alice.post("/egress/token", headers=ns("alpha"))
    assert first.status_code == 201
    token = first.json()["token"]
    assert token.startswith("yns_alpha_") and len(token) > 40
    mode = await alice.get("/egress/mode", headers=ns("alpha"))
    assert mode.json()["token_set"] is True and token not in mode.text
    stored = await session.scalar(
        text("SELECT egress_token_hash FROM namespaces WHERE name = 'alpha'")
    )
    assert stored == hashlib.sha256(token.encode()).hexdigest()
    assert token not in str((await session.execute(text("SELECT * FROM namespaces"))).all())
    second = (await alice.post("/egress/token", headers=ns("alpha"))).json()["token"]
    assert second != token
    assert await w.app.state.secrets.get(f"egress/token/{w.namespaces['alpha']}") == second
    rotated = await audit_of(session, AuditEventType.EGRESS_TOKEN_ROTATED)
    assert [e.details for e in rotated] == [{"first": True}, {"first": False}]
    assert token not in str(rotated) and second not in str(rotated)
    await w.close()


# ---- templates -----------------------------------------------------------------------------------


async def test_a_template_opens_nothing_until_the_admin_applies_it(make_app, session, tmp_path):
    w = await build(session, make_app, tmp_path)
    alice = w.users["alice"]
    catalog = (await alice.get("/egress/templates", headers=ns("alpha"))).json()
    assert [t["name"] for t in catalog] == [
        "pypi",
        "npm",
        "github",
        "dify-marketplace",
        "openrouter",
    ]
    assert {t["access"] for t in catalog} == {"read"}
    assert await session.scalar(text("SELECT count(*) FROM egress_resources")) == 0
    r = await add_resource(alice, "alpha", template="pypi")
    assert r.status_code == 201, r.text
    assert (r.json()["name"], r.json()["hosts"], r.json()["access"], r.json()["template"]) == (
        "pypi", ["files.pythonhosted.org", "pypi.org"], "read", "pypi",
    )  # fmt: skip
    created = await audit_of(session, AuditEventType.EGRESS_RESOURCE_CREATED)
    assert [e.details["template"] for e in created] == ["pypi"]
    unknown = await add_resource(alice, "alpha", template="nope")
    assert (unknown.status_code, unknown.json()["detail"]["code"]) == (404, "template_not_found")
    await w.close()


# ---- CLI -----------------------------------------------------------------------------------------


async def test_cli_manages_the_gateway_of_a_namespace(make_app, session, tmp_path, database_url):
    w = await build(session, make_app, tmp_path)
    env = {
        **os.environ,
        "YORATH_DATABASE_URL": database_url,
        "YORATH_SECRET_KEY": w.app.state.settings.secret_key,
    }

    def cli(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "yorath.cli", "namespace", "egress", *args], cwd=CORE,
            capture_output=True, text=True, env=env, input=stdin,
        )  # fmt: skip

    assert cli("mode", "-n", "alpha").stdout == "alpha: off\n"
    assert cli("mode", "enforce", "-n", "alpha").stdout == (
        "alpha: enforce\n"
        "the keys of this Namespace (Deployment keys, API keys) now work only through its "
        "gateway: a direct call is refused with gateway_required\n"
    )
    token = cli("token", "-n", "alpha")
    assert token.returncode == 0 and token.stdout.startswith("yns_alpha_")
    assert "shown once" in token.stderr
    added = cli(
        "resource", "add", "crm", "-n", "alpha", "--host", "crm.alpha.yorath.internal",
        "--upstream", "https://crm.example.com", "--access", "read", "--auth", "bearer",
        "--secret-stdin", stdin=SECRET + "\n",
    )  # fmt: skip
    assert added.returncode == 0, added.stderr
    assert added.stdout == (
        "crm: crm.alpha.yorath.internal → https://crm.example.com "
        "(read; external_service; bearer, secret set)\n"
    )
    assert SECRET not in added.stdout
    applied = cli("template", "apply", "pypi", "-n", "alpha")
    assert applied.stdout == "pypi: files.pythonhosted.org, pypi.org (read; external_service)\n"
    listed = cli("resource", "list", "-n", "alpha").stdout.splitlines()
    assert [line.split(":")[0] for line in listed] == ["crm", "pypi", "yorath"]
    assert "made by Yorath" in listed[2]
    refused = cli("resource", "rm", "yorath", "-n", "alpha")
    assert (refused.returncode, refused.stderr) == (
        2, "error (forbidden): yorath is made by Yorath: it can only be disabled\n",
    )  # fmt: skip
    assert cli("resource", "disable", "crm", "-n", "alpha").stdout.endswith("; disabled)\n")
    assert cli("resource", "rm", "pypi", "-n", "alpha").stdout == "pypi: removed from alpha\n"
    status = cli("status", "-n", "alpha").stdout.splitlines()
    assert status[0] == "alpha: mode enforce, gateway pending"
    assert "  network: yorath_ns_alpha" in status
    assert "  HTTPS_PROXY=http://gateway:3128 HTTP_PROXY=http://gateway:3128" in status
    no_ca = cli("ca", "-n", "alpha")
    assert (no_ca.returncode, no_ca.stderr.startswith("error (ca_not_ready)")) == (2, True)
    assert "pypi" in cli("template", "list").stdout
    # what the API sees is what the CLI did, on behalf of the owner
    names = (await session.scalars(text("SELECT name FROM egress_resources ORDER BY name"))).all()
    assert list(names) == ["crm", "yorath"]
    assert await w.app.state.secrets.get(
        await session.scalar(text("SELECT secret_ref FROM egress_resources WHERE name = 'crm'"))
    ) == SECRET  # fmt: skip
    await w.close()
