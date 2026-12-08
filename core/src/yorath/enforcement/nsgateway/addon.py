"""The Namespace gateway on mitmproxy: the adapter between the proxy and ``rules``.

Loaded by ``mitmdump -s``; started by ``python -m yorath.enforcement.nsgateway``. Nothing is
decided here: a hook turns what mitmproxy has into a ``Request``, asks ``rules`` and applies the
answer. Found by the spike and kept:

* the decision is taken on the request headers, before the body, and the body is then streamed:
  otherwise a two-way stream (gRPC) never starts and a streamed request would leave for the
  address in the scenario before it is replaced with the real one;
* ``host_header`` and not ``headers["Host"]``: a separate ``Host`` next to ``:authority`` makes an
  HTTP/2 system answer 400;
* a refused mail command is emptied: ``kill()`` closes the connection, but the message in flight
  would still go out.
"""

import asyncio
import ipaddress
import json
import logging
import os
import socket
from typing import Any

from mitmproxy import http, tcp, tls
from mitmproxy.proxy import server_hooks

from yorath.enforcement.nsgateway import rules
from yorath.enforcement.nsgateway.sync import POLL_SECONDS, Sync, http_transport

log = logging.getLogger("yorath.nsgateway")
META = "yorath_egress"
REFUSED = "yorath egress: "  # the start of a connection error the gateway itself made


def _literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def _trace_id(headers: http.Headers) -> str | None:
    """The trace id of a W3C ``traceparent``: ``00-<trace id>-<span id>-<flags>``."""
    parts = (headers.get("traceparent") or "").split("-")
    return parts[1] if len(parts) == 4 and len(parts[1]) == 32 else None


class Gateway:
    def __init__(self, sync: Sync, poll_seconds: float = POLL_SECONDS) -> None:
        self.sync, self.poll_seconds = sync, poll_seconds
        self._task: asyncio.Task | None = None

    # ---- the core -------------------------------------------------------------------------------

    def running(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def _loop(self) -> None:
        was = None
        while True:
            try:
                await asyncio.to_thread(self.sync.poll)
                batch = self.sync.events.take()
                if batch and not await asyncio.to_thread(self.sync.send, batch):
                    self.sync.events.give_back(batch)
            except Exception:  # the loop outlives any single failure
                log.exception("sync with the core failed")
            if self.sync.last_error != was:
                was = self.sync.last_error
                log.warning("core: %s", was or "settings received")
            await asyncio.sleep(self.poll_seconds)

    async def done(self) -> None:
        batch = self.sync.events.take(everything=True)
        if batch:
            await asyncio.to_thread(self.sync.send, batch)

    # ---- HTTP -----------------------------------------------------------------------------------

    def _refuse(self, flow: http.HTTPFlow, d: rules.Decision, host: str, port: int) -> None:
        ready = d.reason != rules.NOT_READY
        if ready:
            self.sync.events.add(
                "blocked", host=host, port=port, method=flow.request.method,
                path=None if flow.request.method == "CONNECT"
                else rules.safe_path(flow.request.path),
                reason=d.reason, resource=d.resource,
            )  # fmt: skip
        config = self.sync.config
        flow.response = http.Response.make(
            403 if ready else 503,
            json.dumps({
                "error": "egress_denied", "reason": d.reason, "host": host,
                "namespace": config.namespace if config else self.sync.namespace,
            }),
            {"Content-Type": "application/json", "X-Yorath-Egress": "denied"},
        )  # fmt: skip

    def http_connect(self, flow: http.HTTPFlow) -> None:
        host, port = flow.request.host, flow.request.port
        d = rules.decide_connect(self.sync.config, host, port)
        if not d.allow:
            self._refuse(flow, d, host, port)

    def requestheaders(self, flow: http.HTTPFlow) -> None:
        if flow.response is not None:
            return
        request = flow.request
        # the address the request really goes to, not the ``Host`` header: a client could open a
        # tunnel to one resource and name another in the header to borrow its rights
        host, port = request.host, request.port
        d = rules.decide(
            self.sync.config,
            rules.Request(
                request.scheme, host, port, request.method, request.path,
                tuple(request.headers.items(multi=True)),
            ),
        )  # fmt: skip
        if not d.allow:
            self._refuse(flow, d, host, port)
            return
        flow.metadata[META] = {
            "host": host.lower(), "port": port, "method": request.method,
            "path": rules.safe_path(request.path), "resource": d.resource, "learned": d.learned,
            "write": d.write, "journal_write": d.journal_write or (d.learned and d.write),
            "trace_id": _trace_id(request.headers),
        }  # fmt: skip
        for name in d.remove_headers:
            del request.headers[name]
        for name, value in d.set_headers:
            request.headers[name] = value
        if d.host is not None:
            request.scheme, request.host, request.port = d.scheme, d.host, d.port
            if d.path is not None:
                request.path = d.path
            request.host_header = d.host_header
        else:
            default = 443 if request.scheme == "https" else 80
            request.host_header = host if port == default else f"{host}:{port}"
        request.stream = True

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        """Pass a response through as it arrives: by default the whole body is buffered, which
        turns the token stream of a model into one late chunk."""
        if META in flow.metadata and flow.response is not None:
            flow.response.stream = True

    def response(self, flow: http.HTTPFlow) -> None:
        meta = flow.metadata.get(META)
        if meta is None or flow.response is None:
            return
        where = {"host": meta["host"], "port": meta["port"]}
        if meta["learned"]:
            self.sync.events.add("learned", method=meta["method"], path=meta["path"], **where)
        if meta["journal_write"]:
            self.sync.events.add(
                "allowed", resource=meta["resource"], method=meta["method"], path=meta["path"],
                status=flow.response.status_code, trace_id=meta["trace_id"], **where,
            )  # fmt: skip
        elif not meta["write"] and not meta["learned"]:
            size = int(flow.response.headers.get("content-length") or 0)
            self.sync.events.read(meta["resource"], meta["host"], size)

    def error(self, flow: http.HTTPFlow) -> None:
        meta = flow.metadata.get(META)
        message = str(flow.error) if flow.error else ""
        if meta is None or REFUSED in message:
            return
        self.sync.events.add(
            "failed", host=meta["host"], port=meta["port"], resource=meta["resource"],
            method=meta["method"], path=meta["path"], error=message[:200],
        )  # fmt: skip

    # ---- the connection to the real system ------------------------------------------------------

    async def server_connect(self, data: server_hooks.ServerConnectionHookData) -> None:
        """Checks the address a name leads to and connects to exactly that address."""
        if data.server.address is None:
            return
        host, port = data.server.address
        private_ok = rules.private_allowed(self.sync.config, host, port)
        if _literal(host):
            addresses = [host]
        else:
            try:
                found = await asyncio.get_running_loop().getaddrinfo(
                    host, port, type=socket.SOCK_STREAM
                )
            except OSError:
                return  # mitmproxy reports the name that does not resolve
            addresses = [info[4][0] for info in found]
        for address in addresses:
            reason = rules.check_address(private_ok, address)
            if reason is not None:
                self.sync.events.add("blocked", host=host.lower(), port=port, reason=reason)
                data.server.error = f"{REFUSED}{reason}"
                return
        if addresses and not _literal(host):
            # connect to an address that was checked, not to whatever the name says a moment
            # later: a name with a zero lifetime could lead outside now and inside then
            if data.server.sni is None:
                data.server.sni = host
            data.server.address = (await self._reachable(addresses, port), port)

    @staticmethod
    async def _reachable(addresses: list[str], port: int) -> str:
        """The first address that accepts a connection; the first one when none does (mitmproxy
        then reports the failure). A name with one address is not probed."""
        unique = list(dict.fromkeys(addresses))
        if len(unique) == 1:
            return unique[0]
        for address in unique:
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(address, port), 3)
            except (TimeoutError, OSError):
                continue
            writer.close()
            return address
        return unique[0]

    def tls_failed_client(self, data: tls.TlsData) -> None:
        """The runtime refused the certificate of the gateway: its root is not trusted there."""
        sni = data.context.client.sni
        if sni:
            self.sync.events.add(
                "failed", host=sni.lower(), port=443,
                error="the client does not trust the gateway certificate",
            )  # fmt: skip

    # ---- mail -----------------------------------------------------------------------------------

    def tcp_start(self, flow: tcp.TCPFlow) -> None:
        port = flow.client_conn.sockname[1]
        config = self.sync.config
        resource = rules.mail_resource(config, port)
        if resource is None or config is None:
            flow.kill()
            return
        session = rules.MailSession(resource, config.token)
        flow.metadata[META] = session
        reason = session.start()
        if reason is not None:
            session.denied = reason
            self._mail_blocked(session, port, reason, None)
            flow.kill()

    def _mail_blocked(
        self, session: rules.MailSession, port: int, reason: str, command: str | None
    ) -> None:
        resource = session.resource
        self.sync.events.add(
            "blocked", host=resource.hosts[0] if resource.hosts else resource.name, port=port,
            resource=resource.name, protocol=resource.protocol, reason=reason, command=command,
        )  # fmt: skip

    def tcp_message(self, flow: tcp.TCPFlow) -> None:
        session: Any = flow.metadata.get(META)
        message = flow.messages[-1]
        if not isinstance(session, rules.MailSession) or not message.from_client:
            return
        was = session.denied
        out = session.client_data(message.content)
        if out is not None:
            message.content = out
            return
        message.content = b""
        if was is None:
            command = session.denied
            reason = command if command == rules.TOKEN_WITHOUT_SECRET else rules.WRITE
            self._mail_blocked(
                session, flow.client_conn.sockname[1], reason,
                None if reason == command else command,
            )  # fmt: skip
            flow.kill()

    def _mail_end(self, flow: tcp.TCPFlow, error: str | None) -> None:
        session: Any = flow.metadata.get(META)
        if not isinstance(session, rules.MailSession) or session.denied is not None:
            return
        resource, port = session.resource, flow.client_conn.sockname[1]
        host = resource.hosts[0] if resource.hosts else resource.name
        if error is not None:
            self.sync.events.add(
                "failed", host=host, port=port, resource=resource.name,
                protocol=resource.protocol, error=error[:200],
            )  # fmt: skip
        elif session.wrote:
            writes = [c for c in session.commands if c not in rules.MAIL_READ[resource.protocol]]
            self.sync.events.add(
                "allowed", host=host, port=port, resource=resource.name,
                protocol=resource.protocol, command=",".join(dict.fromkeys(writes))[:32],
            )  # fmt: skip
        else:
            self.sync.events.read(resource.name, host)

    def tcp_end(self, flow: tcp.TCPFlow) -> None:
        self._mail_end(flow, None)

    def tcp_error(self, flow: tcp.TCPFlow) -> None:
        self._mail_end(flow, str(flow.error) if flow.error else "connection error")


def from_env() -> Gateway:
    env = os.environ
    sync = Sync(
        namespace=env["YORATH_GW_NAMESPACE"],
        key=env["YORATH_GW_KEY"],
        transport=http_transport(env.get("YORATH_GW_CORE_URL", "http://core:8000")),
    )
    return Gateway(sync, float(env.get("YORATH_GW_POLL_SECONDS", POLL_SECONDS)))


addons = [from_env()] if "YORATH_GW_KEY" in os.environ else []
