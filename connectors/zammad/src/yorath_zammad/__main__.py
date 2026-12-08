"""``python -m yorath_zammad``: the connector on ``0.0.0.0:8080``, MCP at ``/mcp``.

``YORATH_ZAMMAD_PORT`` changes the port; ``YORATH_ZAMMAD_ALLOWED_HOSTS`` (comma separated, e.g.
``connector-zammad:8080``) turns on the MCP DNS rebinding check for those Host headers.
"""

import os

import uvicorn

from yorath_zammad.server import build_server


def main() -> None:
    hosts = [h.strip() for h in os.environ.get("YORATH_ZAMMAD_ALLOWED_HOSTS", "").split(",")]
    _, app = build_server(allowed_hosts=[h for h in hosts if h] or None)
    port = int(os.environ.get("YORATH_ZAMMAD_PORT", "8080"))
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")  # noqa: S104 — a container


if __name__ == "__main__":
    main()
