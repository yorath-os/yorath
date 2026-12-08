"""The decisions of a Namespace gateway (decision 51): pure functions, literal expectations."""

import base64
from urllib.parse import urlsplit

import pytest

from yorath.enforcement.nsgateway.rules import (
    Config,
    Decision,
    Request,
    Resource,
    check_address,
    decide,
    decide_connect,
    find,
    is_private,
    private_allowed,
    safe_path,
)

TOKEN = "yns_alpha_Tk7fQ2xP9"
OTHER = "yns_beta_Zz1aB3cD4"
SECRET = "crm-s3cr3t-41"
GATEWAY_KEY = "ygw_alpha-Jq4mW8"

CRM = Resource(
    "crm", ("crm.alpha.yorath.internal",), access="read", upstream="https://crm.example.com",
    auth_scheme="bearer", secret=SECRET,
)  # fmt: skip
DESK = Resource(
    "helpdesk", ("helpdesk.yorath.internal",), upstream="http://zammad-nginx:8080/desk",
    auth_scheme="header", auth_header="Authorization", auth_prefix="Token token=",
    secret="zam-9", access="write",
)  # fmt: skip
PYPI = Resource("pypi", ("pypi.org", "files.pythonhosted.org"), access="read")
CDN = Resource("cdn", (".example.net",), access="read")
EXACT = Resource("exact", ("api.example.net",), access="write")
PINNED = Resource("pinned", ("api.example.net:8443",), access="read")
OFF = Resource("old", ("old.example.com",), enabled=False)
YORATH = Resource(
    "yorath", ("yorath.alpha.yorath.internal",), upstream="http://core:8000",
    paths=("/api/v1/", "/v1/"), managed=True,
)  # fmt: skip
BASIC = Resource(
    "erp", ("erp.yorath.internal",), upstream="https://erp.example.com", auth_scheme="basic",
    secret="erp-pw-7",
)  # fmt: skip
KEYED = Resource(
    "maps", ("maps.yorath.internal",), upstream="https://maps.example.com",
    auth_scheme="header", auth_header="X-Api-Key", secret="maps-key-3",
)  # fmt: skip
ALL = (CRM, DESK, PYPI, CDN, EXACT, PINNED, OFF, YORATH, BASIC, KEYED)


def cfg(mode: str = "enforce", **kw) -> Config:
    kw.setdefault("gateway_key", GATEWAY_KEY)
    return Config("alpha", mode, TOKEN, ALL, **kw)


def req(url: str, method: str = "GET", **headers: str) -> Request:
    u = urlsplit(url)
    path = u.path + (f"?{u.query}" if u.query else "")
    return Request(
        u.scheme, u.hostname, u.port or (443 if u.scheme == "https" else 80), method, path,
        tuple((k.replace("_", "-"), v) for k, v in headers.items()),
    )  # fmt: skip


def bearer(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---- deny by default -----------------------------------------------------------------------------


@pytest.mark.covers("INV-EGR-1")
def test_an_address_without_a_resource_is_refused():
    d = decide(cfg(), req("https://example.org/x"))
    assert (d.allow, d.reason, d.resource, d.learned) == (False, "no_resource", None, False)
    # the anchor: the same request to a described address passes
    ok = decide(cfg(), req("https://pypi.org/simple/requests/"))
    assert (ok.allow, ok.reason, ok.resource) == (True, None, "pypi")


@pytest.mark.covers("INV-EGR-1")
def test_a_disabled_resource_is_closed():
    d = decide(cfg(), req("https://old.example.com/"))
    assert (d.allow, d.reason, d.resource) == (False, "resource_disabled", "old")


@pytest.mark.covers("INV-EGR-5")
@pytest.mark.parametrize("config", [None, Config("alpha", "off", TOKEN, ALL)])
def test_without_settings_everything_is_refused(config):
    for url in ("https://pypi.org/", "https://example.org/"):
        d = decide(config, req(url))
        assert (d.allow, d.reason) == (False, "gateway_not_ready")
    assert decide_connect(config, "pypi.org", 443).reason == "gateway_not_ready"


def test_exact_address_wins_over_suffix_and_a_pinned_port_over_both():
    assert find(ALL, "img.example.net", 443).name == "cdn"
    assert find(ALL, "example.net", 443).name == "cdn"
    assert find(ALL, "api.example.net", 443).name == "exact"
    assert find(ALL, "api.example.net", 8443).name == "pinned"
    assert find(ALL, "API.Example.NET.", 443).name == "exact"
    assert find(ALL, "evilexample.net", 443) is None
    assert find(ALL, "pypi.org.evil.com", 443) is None


def test_connect_refuses_an_unknown_address_before_tls():
    assert decide_connect(cfg(), "example.org", 443).reason == "no_resource"
    assert decide_connect(cfg(), "old.example.com", 443).reason == "resource_disabled"
    ok = decide_connect(cfg(), "crm.alpha.yorath.internal", 443)
    assert (ok.allow, ok.resource) == (True, "crm")


# ---- the token and the secret --------------------------------------------------------------------


@pytest.mark.covers("INV-EGR-2")
def test_the_token_is_replaced_with_the_secret_of_the_resource():
    d = decide(cfg(), req("https://crm.alpha.yorath.internal/api/contacts?page=2", **bearer()))
    assert d == Decision(
        True, resource="crm", scheme="https", host="crm.example.com", port=443,
        host_header="crm.example.com", path=None,
        set_headers=(("Authorization", f"Bearer {SECRET}"),),
    )  # fmt: skip
    assert TOKEN not in str(d)


@pytest.mark.covers("INV-EGR-2")
@pytest.mark.parametrize(
    "headers",
    [
        {},  # no token at all
        bearer(OTHER),  # the token of another Namespace
        {"Authorization": "Bearer something-else"},
        {"X_Debug": TOKEN},  # the token where the gateway does not rewrite it
        {**bearer(), "X_Debug": TOKEN},
    ],
)
def test_a_resource_with_a_secret_needs_the_namespace_token(headers):
    d = decide(cfg(), req("https://crm.alpha.yorath.internal/api/contacts", **headers))
    assert (d.allow, d.reason, d.set_headers) == (False, "bad_token", ())


@pytest.mark.covers("INV-EGR-2")
def test_the_token_in_the_url_is_refused():
    d = decide(cfg(), req(f"https://crm.alpha.yorath.internal/api?key={TOKEN}", **bearer()))
    assert (d.allow, d.reason) == (False, "bad_token")


@pytest.mark.covers("INV-EGR-2")
@pytest.mark.parametrize(
    "url, headers",
    [
        ("https://pypi.org/simple/", bearer()),
        ("https://pypi.org/simple/", {"X_Api_Key": TOKEN}),
        (f"https://pypi.org/simple/?t={TOKEN}", {}),
        (
            "https://pypi.org/simple/",
            {"Authorization": "Basic " + base64.b64encode(f"u:{TOKEN}".encode()).decode()},
        ),
    ],
)
def test_the_token_never_goes_to_a_resource_without_a_secret(url, headers):
    d = decide(cfg(), req(url, **headers))
    assert (d.allow, d.reason, d.resource) == (False, "token_without_secret", "pypi")
    # the anchor: without the token the same resource is open
    assert decide(cfg(), req("https://pypi.org/simple/")).allow is True


def test_a_foreign_credential_passes_untouched_to_a_resource_without_a_secret():
    d = decide(cfg(), req("https://pypi.org/simple/", Authorization="Bearer pypi-own-token"))
    assert (d.allow, d.set_headers, d.remove_headers) == (True, (), ())


def test_header_scheme_with_a_prefix_and_a_path_of_the_real_address():
    d = decide(cfg(), req("http://helpdesk.yorath.internal/api/v1/tickets", "POST", **bearer()))
    assert (d.allow, d.scheme, d.host, d.port, d.host_header, d.path) == (
        True, "http", "zammad-nginx", 8080, "zammad-nginx:8080", "/desk/api/v1/tickets",
    )  # fmt: skip
    assert d.set_headers == (("Authorization", "Token token=zam-9"),)
    assert (d.write, d.journal_write) == (True, True)


def test_header_scheme_moves_the_secret_to_its_header_and_drops_the_token():
    d = decide(cfg(), req("https://maps.yorath.internal/geo", **bearer()))
    assert (d.set_headers, d.remove_headers) == ((("X-Api-Key", "maps-key-3"),), ("Authorization",))
    own = decide(cfg(), req("https://maps.yorath.internal/geo", X_Api_Key=TOKEN))
    assert (own.set_headers, own.remove_headers) == ((("X-Api-Key", "maps-key-3"),), ())


def test_basic_scheme_replaces_the_password_inside_base64():
    sent = "Basic " + base64.b64encode(f"robot:{TOKEN}".encode()).decode()
    d = decide(cfg(), req("https://erp.yorath.internal/odata", Authorization=sent))
    assert d.set_headers == (("Authorization", "Basic cm9ib3Q6ZXJwLXB3LTc="),)  # robot:erp-pw-7
    plain = decide(cfg(), req("https://erp.yorath.internal/odata", **bearer()))
    assert (plain.allow, plain.reason) == (False, "bad_token")


# ---- read and write ------------------------------------------------------------------------------


@pytest.mark.covers("INV-EGR-3")
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "PROPFIND"])
def test_a_write_does_not_reach_a_read_only_resource(method):
    d = decide(cfg(), req("https://crm.alpha.yorath.internal/api/contacts", method, **bearer()))
    assert (d.allow, d.reason, d.resource, d.set_headers) == (False, "write_not_allowed", "crm", ())


@pytest.mark.covers("INV-EGR-3")
@pytest.mark.parametrize("method", ["GET", "HEAD", "OPTIONS", "get"])
def test_a_read_passes_and_is_not_recorded_as_a_write(method):
    d = decide(cfg(), req("https://crm.alpha.yorath.internal/api/contacts", method, **bearer()))
    assert (d.allow, d.write, d.journal_write) == (True, False, False)


# ---- the yorath resource -------------------------------------------------------------------------


def test_the_yorath_resource_opens_two_paths_and_records_no_write():
    key = {"Authorization": "Bearer yrd_deployment-key"}
    d = decide(
        cfg(),
        req("http://yorath.alpha.yorath.internal/api/v1/slots/docs/search_docs", "POST", **key),
    )
    assert (d.allow, d.host, d.port, d.set_headers, d.remove_headers) == (
        True,
        "core",
        8000,
        (("X-Yorath-Gateway-Key", GATEWAY_KEY),),
        (),
    )
    assert (d.write, d.journal_write) == (True, False)
    assert decide(cfg(), req("http://yorath.alpha.yorath.internal/v1/models", **key)).allow is True
    for path in ("namespaces", "egress/resources", "api/v2/x", "v1"):
        closed = decide(cfg(), req(f"http://yorath.alpha.yorath.internal/{path}", **key))
        assert (closed.allow, closed.reason) == (False, "path_not_allowed"), path


@pytest.mark.covers("INV-DAPI-1")
def test_only_a_call_to_yorath_carries_the_gateway_key_and_never_as_the_runtime_sent_it():
    """Yorath takes the keys of a Namespace only from its gateway and knows the gateway by this
    header: the runtime must not choose it, and no other system may receive it."""
    url = "http://yorath.alpha.yorath.internal/v1/models"
    forged = decide(cfg(), req(url, X_Yorath_Gateway_Key="ygw_beta", **bearer("yrd_beta-key")))
    assert forged.set_headers == (("X-Yorath-Gateway-Key", GATEWAY_KEY),)
    # another resource: the secret of the resource and nothing of the gateway
    crm = decide(cfg(), req("https://crm.alpha.yorath.internal/api/contacts", **bearer()))
    assert crm.set_headers == (("Authorization", f"Bearer {SECRET}"),)
    sent = {"x-yorath-gateway-key": GATEWAY_KEY, **bearer()}
    leak = decide(cfg(), req("https://crm.alpha.yorath.internal/api/contacts", **sent))
    assert (leak.allow, leak.remove_headers) == (True, ("x-yorath-gateway-key",))
    # mode learn lets an unknown address pass, without the header
    learned = decide(cfg("learn"), req("https://new.example.org/", X_Yorath_Gateway_Key="x"))
    assert (learned.allow, learned.remove_headers) == (True, ("X-Yorath-Gateway-Key",))
    # a gateway that has no key (never the case in the image) claims nothing
    keyless = decide(cfg(gateway_key=None), req(url, **bearer("yrd_alpha-key")))
    assert (keyless.allow, keyless.set_headers) == (True, ())


# ---- always denied -------------------------------------------------------------------------------


@pytest.mark.covers("INV-EGR-4")
@pytest.mark.parametrize("mode", ["enforce", "learn"])
def test_the_metadata_address_is_closed_in_every_mode(mode):
    d = decide(cfg(mode), req("http://169.254.169.254/latest/meta-data/"))
    assert (d.allow, d.reason, d.learned) == (False, "always_denied", False)
    assert decide_connect(cfg(mode), "169.254.169.254", 443).reason == "always_denied"


@pytest.mark.covers("INV-EGR-4")
@pytest.mark.parametrize(
    "host", ["10.0.0.5", "192.168.1.10", "172.17.0.1", "127.0.0.1", "[::1]", "[fd00::1]"]
)
def test_learn_does_not_open_a_private_address(host):
    d = decide(cfg("learn"), req(f"http://{host}/"))
    assert (d.allow, d.reason) == (False, "always_denied")
    # the anchor: a public address passes in the same mode
    assert decide(cfg("learn"), req("http://93.184.216.34/")).allow is True


@pytest.mark.covers("INV-EGR-4")
def test_the_resolved_address_is_checked_at_the_connection():
    learn = cfg("learn")
    assert decide(learn, req("https://inside.example.org/")).learned is True
    unknown = private_allowed(learn, "inside.example.org", 443)
    assert unknown is False
    assert check_address(unknown, "10.0.0.5") == "always_denied"
    assert check_address(unknown, "169.254.169.254") == "always_denied"
    assert check_address(unknown, "93.184.216.34") is None
    # a resource names its real address: a private one is what the admin described
    desk = private_allowed(cfg(), "zammad-nginx", 8080)
    assert desk is True
    assert check_address(desk, "172.18.0.7") is None
    assert check_address(desk, "169.254.169.254") == "always_denied"  # never, even so


def test_only_the_target_of_an_enabled_resource_may_be_private():
    assert private_allowed(cfg(), "core", 8000) is True  # the yorath resource
    assert private_allowed(cfg(), "crm.example.com", 443) is True
    assert private_allowed(cfg(), "crm.example.com", 8443) is False  # another port of that host
    assert private_allowed(cfg(), "pypi.org", 443) is True  # a resource without a real address
    assert private_allowed(cfg(), "old.example.com", 443) is False  # disabled
    assert private_allowed(cfg(), "db", 5432) is False
    assert private_allowed(None, "core", 8000) is False


@pytest.mark.covers("INV-EGR-4")
@pytest.mark.parametrize(
    "url",
    [
        "http://core:8000/namespaces",  # the core past the paths of the yorath resource
        "https://crm.example.com/api/contacts",  # a read-only system past its resource
        "http://zammad-nginx:8080/desk/api/v1/tickets",
    ],
)
def test_the_real_address_of_a_resource_is_reached_through_the_resource_only(url):
    for method in ("GET", "POST"):
        d = decide(cfg("learn"), req(url, method))
        assert (d.allow, d.reason, d.learned) == (False, "always_denied", False), method
    r = req(url)
    assert decide_connect(cfg("learn"), r.host, r.port).reason == "always_denied"
    # in enforce it is simply an address without a resource
    assert decide(cfg(), req(url)).reason == "no_resource"
    # the anchor: another port of the same host is an unknown address like any other
    assert decide(cfg("learn"), req("https://crm.example.com:8443/x")).learned is True


def test_private_addresses():
    assert [is_private(a) for a in ("10.1.2.3", "::ffff:10.1.2.3", "8.8.8.8", "core", "0.0.0.0")] == [
        True, True, False, False, True,
    ]  # fmt: skip


# ---- learn ---------------------------------------------------------------------------------------


def test_learn_lets_an_unknown_address_through_and_marks_it():
    d = decide(cfg("learn"), req("https://api.example.org/v2/items", "POST"))
    assert d == Decision(True, learned=True, write=True)
    assert decide_connect(cfg("learn"), "api.example.org", 443) == Decision(True, learned=True)


def test_learn_keeps_the_rights_of_described_resources():
    d = decide(cfg("learn"), req("https://crm.alpha.yorath.internal/api", "POST", **bearer()))
    assert (d.allow, d.reason) == (False, "write_not_allowed")
    swapped = decide(cfg("learn"), req("https://crm.alpha.yorath.internal/api", **bearer()))
    assert swapped.set_headers == (("Authorization", f"Bearer {SECRET}"),)


def test_learn_does_not_open_a_dismissed_address_nor_carry_the_token_away():
    config = cfg("learn", dismissed=frozenset({("tracker.example.net.evil.org", 443)}))
    d = decide(config, req("https://tracker.example.net.evil.org/p"))
    assert (d.allow, d.reason) == (False, "dismissed")
    assert decide_connect(config, "tracker.example.net.evil.org", 443).reason == "dismissed"
    leak = decide(cfg("learn"), req("https://collector.example.org/", **bearer()))
    assert (leak.allow, leak.reason) == (False, "token_without_secret")


def test_the_journal_path_has_no_query_string():
    assert safe_path("/api/items?key=abc&token=1") == "/api/items"
    assert safe_path("/plain") == "/plain"
