"""The catalog of Egress Resource templates: every address is one the gateway can match."""

from yorath.control.egress.service import HOST, covers, template_for, templates


def test_every_template_has_valid_lowercase_addresses():
    catalog = templates()
    assert len(catalog) == 5
    for t in catalog:
        assert t.hosts, t.name
        for host in t.hosts:
            assert HOST.match(host) and host == host.lower(), (t.name, host)


def test_suffix_and_exact_addresses():
    assert covers("pypi.org", "pypi.org") is True
    assert covers("pypi.org", "evil-pypi.org") is False
    assert covers(".r2.cloudflarestorage.com", "abc.r2.cloudflarestorage.com") is True
    assert covers(".r2.cloudflarestorage.com", "r2.cloudflarestorage.com") is True
    assert covers(".r2.cloudflarestorage.com", "evilr2.cloudflarestorage.com") is False


def test_the_hint_for_an_address_of_the_catalog():
    assert template_for("files.pythonhosted.org") == "pypi"
    assert template_for("api.github.com") == "github"
    assert template_for("example.org") is None
