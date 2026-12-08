"""``python -m yorath.enforcement.nsgateway``: starts mitmdump as the gateway of one Namespace.

The environment gives everything: ``YORATH_GW_NAMESPACE``, ``YORATH_GW_KEY``,
``YORATH_GW_CORE_URL``; ``YORATH_GW_MAIL`` lists the mail ports as ``<port>=<tls|tcp>://<host>:
<port>``, comma separated (mitmproxy opens its ports at start, so a change of them restarts the
gateway); ``YORATH_GW_CONFDIR`` is where the root certificate of the Namespace lives.
"""

import os
from pathlib import Path

PROXY_PORT = 3128


def arguments(env: dict[str, str]) -> list[str]:
    args = ["mitmdump", "--mode", f"regular@{env.get('YORATH_GW_PORT', PROXY_PORT)}"]
    for item in filter(None, (env.get("YORATH_GW_MAIL") or "").split(",")):
        port, _, upstream = item.partition("=")
        scheme, _, address = upstream.partition("://")
        if not port.isdigit() or scheme not in ("tls", "tcp") or ":" not in address:
            raise SystemExit(f"YORATH_GW_MAIL: cannot read {item!r}")
        args += ["--mode", f"reverse:{scheme}://{address}@{port}"]
    options = {
        "confdir": env.get("YORATH_GW_CONFDIR", "/ca"),
        "block_global": "false",  # the clients are the containers of the Namespace network
        "connection_strategy": "lazy",  # nothing is connected before the decision
        "flow_detail": "0",
    }
    if env.get("YORATH_GW_UPSTREAM_CA"):
        options["ssl_verify_upstream_trusted_ca"] = env["YORATH_GW_UPSTREAM_CA"]
    for name, value in options.items():
        args += ["--set", f"{name}={value}"]
    return [*args, "-q", "-s", str(Path(__file__).with_name("addon.py"))]


def main() -> None:
    for name in ("YORATH_GW_NAMESPACE", "YORATH_GW_KEY"):
        if not os.environ.get(name):
            raise SystemExit(f"{name} is not set")
    args = arguments(dict(os.environ))
    os.execvp(args[0], args)


if __name__ == "__main__":
    main()
