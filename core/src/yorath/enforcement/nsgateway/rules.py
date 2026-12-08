"""The decisions of a Namespace gateway: pure functions, no input or output.

A request is let through only to an enabled resource of the Namespace (mode ``enforce``) or, in
mode ``learn``, also to an unknown address, which is recorded. The Namespace token never leaves the
gateway: in a request to a resource it is replaced with the secret of the resource, anywhere else
the request is refused. The metadata address is closed in every mode; a private address is
reachable only as the real address of a resource.
"""

import base64
import binascii
import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MODES = ("enforce", "learn")
# never reachable, whatever the mode and whatever a resource says: the metadata service of a VPS
NEVER = ipaddress.ip_network("169.254.0.0/16")

# reasons of a refusal, as the runtime and the journal see them
NOT_READY = "gateway_not_ready"
NO_RESOURCE = "no_resource"
DISMISSED = "dismissed"
DISABLED = "resource_disabled"
PATH = "path_not_allowed"
WRITE = "write_not_allowed"
BAD_TOKEN = "bad_token"
TOKEN_WITHOUT_SECRET = "token_without_secret"
ALWAYS = "always_denied"
# on a call through the resource ``yorath`` the gateway proves itself with its gateway key: Yorath
# takes the keys of a Namespace with a gateway only from that gateway. The gateway sets the header
# itself and removes it everywhere else: the runtime cannot choose it, no other system gets it.
GATEWAY_HEADER = "X-Yorath-Gateway-Key"


@dataclass(frozen=True)
class Resource:
    name: str
    hosts: tuple[str, ...]
    access: str = "write"  # read | write
    protocol: str = "http"
    upstream: str | None = None
    listen_port: int | None = None
    auth_scheme: str = "none"  # none | bearer | basic | header
    auth_header: str | None = None
    auth_prefix: str | None = None
    secret: str | None = None
    paths: tuple[str, ...] = ()
    enabled: bool = True
    # calls through it are already in the journal of Yorath: the gateway records no write
    managed: bool = False


@dataclass(frozen=True)
class Config:
    namespace: str
    mode: str
    token: str | None
    resources: tuple[Resource, ...] = ()
    # addresses the admin dismissed: closed in mode learn as well
    dismissed: frozenset[tuple[str, int]] = frozenset()
    # the key of this gateway (never part of the settings the core sends): see GATEWAY_HEADER
    gateway_key: str | None = None


@dataclass(frozen=True)
class Request:
    scheme: str
    host: str
    port: int
    method: str
    path: str  # with the query string, as the client sent it
    headers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Decision:
    allow: bool
    reason: str | None = None
    resource: str | None = None
    learned: bool = False  # mode learn let an unknown address through
    write: bool = False  # the call may change the system
    journal_write: bool = False  # an allowed write that the gateway records
    # where the request goes and what changes in it; ``None`` leaves a part as the client sent it
    scheme: str | None = None
    host: str | None = None
    port: int | None = None
    host_header: str | None = None
    path: str | None = None
    set_headers: tuple[tuple[str, str], ...] = ()
    remove_headers: tuple[str, ...] = ()


def _host(host: str) -> str:
    return host.lower().rstrip(".")


def is_never(host: str) -> bool:
    try:
        return ipaddress.ip_address(host.strip("[]")) in NEVER
    except ValueError:
        return False


def is_private(address: str) -> bool:
    """A private, loopback, link-local or unique-local address; a name is not one."""
    try:
        ip = ipaddress.ip_address(address.strip("[]"))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified


def find(resources: Iterable[Resource], host: str, port: int) -> Resource | None:
    """The HTTP resource of an address. ``host:port`` wins over ``host``, an exact address over a
    domain suffix, a longer suffix over a shorter one; an enabled resource over a disabled one."""
    host = _host(host)
    best: tuple[tuple[int, int, int], Resource] | None = None
    for resource in resources:
        if resource.protocol != "http":
            continue
        for pattern in resource.hosts:
            name, _, pinned = pattern.partition(":")
            if pinned and int(pinned) != port:
                continue
            if name.startswith("."):
                if not (host.endswith(name) or host == name[1:]):
                    continue
                rank = (0, len(name), int(resource.enabled))
            elif host == name:
                rank = (2 if pinned else 1, len(name), int(resource.enabled))
            else:
                continue
            if best is None or rank > best[0]:
                best = (rank, resource)
    return best[1] if best else None


def _b64(value: str) -> str | None:
    try:
        return base64.b64decode(value, validate=True).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def carries(value: str, token: str) -> bool:
    """Whether a header value holds the token: in the clear or inside ``Basic`` base64."""
    if token in value:
        return True
    scheme, _, rest = value.partition(" ")
    if scheme.lower() == "basic":
        plain = _b64(rest.strip())
        return plain is not None and token in plain
    return False


def _deny(reason: str, resource: Resource | None = None, write: bool = False) -> Decision:
    return Decision(False, reason, resource.name if resource else None, write=write)


def _target(resource: Resource, request: Request) -> dict:
    if not resource.upstream:
        return {}
    url = urlsplit(resource.upstream)
    port = url.port or (443 if url.scheme == "https" else 80)
    base = url.path.rstrip("/")
    return {
        "scheme": url.scheme, "host": url.hostname, "port": port, "host_header": url.netloc,
        "path": base + request.path if base else None,
    }  # fmt: skip


def _authorize(
    resource: Resource, request: Request, token: str | None
) -> tuple[str | None, tuple[tuple[str, str], ...], tuple[str, ...]]:
    """(reason of a refusal, headers to set, headers to remove)."""
    holders = [n for n, v in request.headers if token and carries(v, token)]
    in_path = token is not None and token != "" and token in request.path
    if resource.auth_scheme == "none" or not resource.secret:
        # nothing to replace the token with: it must not reach the real system
        return (TOKEN_WITHOUT_SECRET if holders or in_path else None), (), ()
    secret = resource.secret
    target = (resource.auth_header or "Authorization").lower()
    if resource.auth_scheme != "header":
        target = "authorization"
    allowed = {target, "authorization"}
    if not holders or any(n.lower() not in allowed for n in holders):
        # no token, the token of another Namespace, or the token where it would leak
        return BAD_TOKEN, (), ()
    if in_path:
        return BAD_TOKEN, (), ()  # only a header is rewritten: in the URL the token would leak
    remove = tuple(n for n in holders if n.lower() != target)
    if resource.auth_scheme == "bearer":
        return None, (("Authorization", (resource.auth_prefix or "Bearer ") + secret),), remove
    if resource.auth_scheme == "basic":
        sent = next(v for n, v in request.headers if n.lower() == "authorization")
        scheme, _, rest = sent.partition(" ")
        plain = _b64(rest.strip()) if scheme.lower() == "basic" else None
        if plain is None or not token or token not in plain:
            return BAD_TOKEN, (), ()
        encoded = base64.b64encode(plain.replace(token, secret).encode()).decode()
        return None, (("Authorization", "Basic " + encoded),), remove
    header = resource.auth_header or "Authorization"
    return None, ((header, (resource.auth_prefix or "") + secret),), remove


def _own_header(request: Request) -> tuple[str, ...]:
    """The gateway header as the runtime sent it: it never passes as sent."""
    return tuple(n for n, _ in request.headers if n.lower() == GATEWAY_HEADER.lower())


def decide(config: Config | None, request: Request) -> Decision:
    """What to do with one HTTP request of the runtime."""
    if config is None or config.mode not in MODES:
        return _deny(NOT_READY)
    write = request.method.upper() not in READ_METHODS
    host = _host(request.host)
    if is_never(host):
        return _deny(ALWAYS, write=write)
    resource = find(config.resources, host, request.port)
    if resource is None:
        if config.mode != "learn":
            return _deny(NO_RESOURCE, write=write)
        if (host, request.port) in config.dismissed:
            return _deny(DISMISSED, write=write)
        if is_private(host):
            return _deny(ALWAYS, write=write)
        if is_real_address(config, host, request.port):
            # the real address of a resource is reached through the resource only: called
            # directly it would pass by the right, the paths and the journal of the resource
            return _deny(ALWAYS, write=write)
        token = config.token
        if token and (any(carries(v, token) for _, v in request.headers) or token in request.path):
            return _deny(TOKEN_WITHOUT_SECRET, write=write)
        return Decision(True, learned=True, write=write, remove_headers=_own_header(request))
    if not resource.enabled:
        return _deny(DISABLED, resource, write)
    path = request.path.split("?", 1)[0]
    if resource.paths and not any(path.startswith(p) for p in resource.paths):
        return _deny(PATH, resource, write)
    if resource.access == "read" and write:
        return _deny(WRITE, resource, write)
    reason, set_headers, remove = _authorize(resource, request, config.token)
    if reason is not None:
        return _deny(reason, resource, write)
    remove += _own_header(request)
    if resource.managed and config.gateway_key:
        set_headers += ((GATEWAY_HEADER, config.gateway_key),)
    return Decision(
        True, resource=resource.name, write=write, journal_write=write and not resource.managed,
        set_headers=set_headers, remove_headers=remove, **_target(resource, request),
    )  # fmt: skip


def decide_connect(config: Config | None, host: str, port: int) -> Decision:
    """An HTTPS ``CONNECT``: refuse an unknown address before any TLS, when the path and the
    method are not known yet. Everything else is decided on the request inside the tunnel."""
    if config is None or config.mode not in MODES:
        return _deny(NOT_READY)
    host = _host(host)
    if is_never(host):
        return _deny(ALWAYS)
    resource = find(config.resources, host, port)
    if resource is None:
        if config.mode != "learn":
            return _deny(NO_RESOURCE)
        if (host, port) in config.dismissed:
            return _deny(DISMISSED)
        if is_private(host) or is_real_address(config, host, port):
            return _deny(ALWAYS)
        return Decision(True, learned=True)
    if not resource.enabled:
        return _deny(DISABLED, resource)
    return Decision(True, resource=resource.name)


def _real_address(resource: Resource) -> tuple[str | None, int] | None:
    if not resource.upstream:
        return None
    if resource.protocol == "http":
        url = urlsplit(resource.upstream)
        return url.hostname, url.port or (443 if url.scheme == "https" else 80)
    name, _, number = resource.upstream.rpartition("://")[2].rpartition(":")
    return name, int(number)


def is_real_address(config: Config, host: str, port: int) -> bool:
    """Whether the address is the real address of a resource, enabled or not."""
    return any(_real_address(r) == (host, port) for r in config.resources)


def private_allowed(config: Config | None, host: str, port: int) -> bool:
    """Whether a connection target is one a resource names: its real address, or its own address
    when it has no other. Only such a target may be a private address."""
    if config is None:
        return False
    host = _host(host)
    if any(r.enabled and _real_address(r) == (host, port) for r in config.resources):
        return True
    found = find(config.resources, host, port)
    return found is not None and found.enabled and not found.upstream


def check_address(private_ok: bool, address: str) -> str | None:
    """The reason to refuse the address a name resolved to, at the moment of the connection.

    A name that resolves to the metadata address is refused always; to a private address, unless
    the target is the real address of a resource. This is what closes a name that leads inside:
    mode ``learn`` lets an unknown name through, not the core or the database behind it."""
    if is_never(address):
        return ALWAYS
    if is_private(address) and not private_ok:
        return ALWAYS
    return None


def safe_path(path: str) -> str:
    """The path for the journal: no query string, where keys and tokens travel."""
    return path.split("?", 1)[0][:500]


# ---- mail ----------------------------------------------------------------------------------------

MAIL_READ = {
    "imap": frozenset({
        "CAPABILITY", "NOOP", "LOGOUT", "LOGIN", "AUTHENTICATE", "ID", "ENABLE", "NAMESPACE",
        "LIST", "LSUB", "STATUS", "EXAMINE", "SELECT", "FETCH", "SEARCH", "CHECK", "CLOSE",
        "UNSELECT", "IDLE", "DONE", "UID FETCH", "UID SEARCH",
    }),
    "pop3": frozenset({
        "CAPA", "USER", "PASS", "AUTH", "STAT", "LIST", "UIDL", "RETR", "TOP", "NOOP", "QUIT",
        "RSET",
    }),
    "smtp": frozenset(),  # every SMTP session sends
}  # fmt: skip
IMAP_WRITE = frozenset({
    "APPEND", "STORE", "COPY", "MOVE", "EXPUNGE", "DELETE", "CREATE", "RENAME", "SUBSCRIBE",
    "UNSUBSCRIBE", "SETACL", "DELETEACL", "UID STORE", "UID COPY", "UID MOVE", "UID EXPUNGE",
})  # fmt: skip


SMTP_COMMANDS = frozenset({
    "EHLO", "HELO", "AUTH", "MAIL", "RCPT", "DATA", "BDAT", "RSET", "NOOP", "QUIT", "VRFY",
    "STARTTLS",
})  # fmt: skip


def mail_command(protocol: str, line: bytes) -> str | None:
    """The command of one client line: ``a1 UID FETCH …`` → ``UID FETCH``, ``RETR 1`` → ``RETR``.
    ``None`` for what is not a command: an empty line, the text of a message. IMAP literals are
    not followed, so a line of a message body whose second word is a command name counts as that
    command: the error is to the strict side, and a body follows only ``APPEND``, which a
    read-only resource refuses before any body is sent."""
    words = line.decode("latin-1").split()
    if protocol == "imap":
        words = words[1:]
    if not words or not words[0].isalpha():
        return None
    name = words[0].upper()
    if name == "UID" and len(words) > 1:
        name = f"UID {words[1].upper()}"
    known = MAIL_READ["imap"] | IMAP_WRITE if protocol == "imap" else SMTP_COMMANDS
    if protocol != "pop3" and name not in known:
        return None  # a word of a message body, not a command
    return name


def swap_bytes(data: bytes, token: bytes, secret: bytes) -> bytes:
    """Replace the token in the clear (``LOGIN user token``, ``PASS token``) and inside a base64
    word (``AUTH PLAIN …``, ``AUTHENTICATE PLAIN`` continuation)."""
    data = data.replace(token, secret)
    lines = []
    for line in data.split(b"\r\n"):
        words = line.split(b" ")
        for i, word in enumerate(words):
            if len(word) < 8 or len(word) % 4:
                continue
            try:
                plain = base64.b64decode(word, validate=True)
            except (binascii.Error, ValueError):
                continue
            if token in plain:
                words[i] = base64.b64encode(plain.replace(token, secret))
        lines.append(b" ".join(words))
    return b"\r\n".join(lines)


@dataclass
class MailSession:
    """One client connection to a mail port of the gateway."""

    resource: Resource
    token: str | None
    commands: list[str] = field(default_factory=list)
    swapped: bool = False
    denied: str | None = None  # the command that closed the session
    wrote: bool = False

    def start(self) -> str | None:
        """The reason to refuse the connection before a byte goes to the server."""
        if not self.resource.enabled:
            return DISABLED
        if self.resource.protocol == "smtp" and self.resource.access == "read":
            return WRITE
        return None

    def client_data(self, data: bytes) -> bytes | None:
        """What to send to the server instead of what the client sent; ``None`` closes the
        connection and sends nothing: a write to a read-only resource."""
        if self.denied is not None:
            return None
        protocol = self.resource.protocol
        if self.token and self.resource.secret:
            swapped = swap_bytes(data, self.token.encode(), self.resource.secret.encode())
            if swapped != data:
                data, self.swapped = swapped, True
        elif self.token and self.token.encode() in data:
            self.denied = TOKEN_WITHOUT_SECRET
            return None
        for line in data.split(b"\r\n"):
            command = mail_command(protocol, line)
            if command is None:
                continue
            self.commands.append(command)
            if command not in MAIL_READ[protocol]:
                if self.resource.access == "read":
                    self.denied = command
                    return None
                self.wrote = True
        return data


def mail_resource(config: Config | None, port: int) -> Resource | None:
    if config is None:
        return None
    return next(
        (r for r in config.resources if r.protocol != "http" and r.listen_port == port), None
    )
