"""The scenario of acceptance criterion 18: what a runtime does behind the gateway of its
Namespace. It runs in a container of Python 3.13 attached to the Namespace network only, with the
standard library, and knows the addresses of resources and the Namespace token: nothing else.

Reads ``GW_CA`` (the root certificate of the Namespace, PEM), ``NS_TOKEN``, ``NS_NAME`` and
``STEPS`` (JSON: a list of ``[label, method, url, with_token]``; a string in place of
``with_token`` is sent as the bearer key) from the environment and prints one JSON object: what each step got, and whether anything is reachable past the gateway.
"""

import json
import os
import socket
import ssl
import sys
import urllib.error
import urllib.request

PROXY = "http://gateway:3128"


def main() -> None:
    with open("/tmp/ns-ca.pem", "w") as f:
        f.write(os.environ["GW_CA"])
    context = ssl.create_default_context(cafile="/tmp/ns-ca.pem")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}),
        urllib.request.HTTPSHandler(context=context),
    )
    token = os.environ["NS_TOKEN"]
    out: dict = {
        "python": sys.version.split()[0],
        "strict": bool(context.verify_flags & ssl.VERIFY_X509_STRICT),
        "steps": {},
    }
    for label, method, url, with_token in json.loads(os.environ["STEPS"]):
        bearer = with_token if isinstance(with_token, str) else token
        headers = {"Authorization": f"Bearer {bearer}"} if with_token else {}
        data = b'{"title":"printer"}' if method == "POST" else None
        if data:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with opener.open(request, timeout=15) as response:
                status, body = response.status, response.read()
        except urllib.error.HTTPError as exc:
            status, body = exc.code, exc.read()
        except (urllib.error.URLError, OSError) as exc:
            out["steps"][label] = {"error": str(exc)[:200]}
            continue
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = body.decode(errors="replace")[:200]
        out["steps"][label] = {"status": status, "body": parsed}
    # past the gateway: no route and no outside DNS
    direct = {}
    for name, action in (
        ("connect 1.1.1.1:443", lambda: socket.create_connection(("1.1.1.1", 443), timeout=4)),
        ("resolve example.org", lambda: socket.getaddrinfo("example.org", 443)),
    ):
        try:
            action()
            direct[name] = "reached"
        except OSError as exc:
            direct[name] = f"failed: {type(exc).__name__}"
    out["direct"] = direct
    # what the runtime holds: its own environment, where a real secret would be
    out["environment"] = sorted(os.environ)
    print(json.dumps(out))


main()
