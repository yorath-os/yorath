"""Namespace egress gateway (decision 51): Egress Resource and resource request.

An external runtime (Dify, LangGraph, the customer's own code) runs in the network of its Namespace
with no route outside; every call it makes goes through the gateway of the Namespace. An Egress
Resource is a description, not code: the addresses the scenario uses, the real address, the
authorization scheme, a reference to the secret in the secret store and the right ``read | write``.
A resource request is an address the runtime asked for that no resource describes: refused in mode
``enforce``, let through and recorded in mode ``learn``.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, false, true
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from yorath.db import Base, CreatedAt, UUIDPk, enum_column

RESOURCE_NAME = r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$"
# the resource every Namespace gets with its gateway: the operations API and the models of Yorath
YORATH_RESOURCE = "yorath"
YORATH_PATHS = ("/api/v1/", "/v1/")


class EgressMode(StrEnum):
    OFF = "off"  # no gateway: the Namespace network has no way out at all
    ENFORCE = "enforce"  # only what a resource describes
    LEARN = "learn"  # unknown addresses pass and are recorded; the Namespace is open


class ResourceGroup(StrEnum):
    """The three groups of calls of decision 51; one object for the gateway."""

    LOCAL_DATA = "local_data"
    LOCAL_MODEL = "local_model"
    EXTERNAL_SERVICE = "external_service"


class EgressProtocol(StrEnum):
    HTTP = "http"
    IMAP = "imap"
    POP3 = "pop3"
    SMTP = "smtp"


MAIL_PROTOCOLS = frozenset({EgressProtocol.IMAP, EgressProtocol.POP3, EgressProtocol.SMTP})


class AuthScheme(StrEnum):
    NONE = "none"
    BEARER = "bearer"  # Authorization: Bearer <secret>
    BASIC = "basic"  # Authorization: Basic base64(user:<secret>)
    HEADER = "header"  # <auth_header>: <auth_prefix><secret>


class Access(StrEnum):
    READ = "read"
    WRITE = "write"


class RequestState(StrEnum):
    PENDING = "pending"  # refused, waits for the admin
    LEARNED = "learned"  # let through in mode learn
    APPROVED = "approved"  # a resource was made of it
    DISMISSED = "dismissed"  # stays closed and asks no more


class EgressResource(UUIDPk, CreatedAt, Base):
    __tablename__ = "egress_resources"
    __table_args__ = (UniqueConstraint("namespace_id", "name"),)

    namespace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("namespaces.id"))
    name: Mapped[str] = mapped_column(String(63))
    kind: Mapped[ResourceGroup] = mapped_column(enum_column(ResourceGroup, "egress_group"))
    protocol: Mapped[EgressProtocol] = mapped_column(
        enum_column(EgressProtocol, "egress_protocol"), default=EgressProtocol.HTTP
    )
    # addresses the scenario uses: ``host`` or ``host:port``; a leading dot is a domain suffix
    hosts: Mapped[list[str]] = mapped_column(ARRAY(String(255)), default=list, server_default="{}")
    # the real address: a URL for http, ``host:port`` for mail; none means the address as called
    upstream: Mapped[str | None] = mapped_column(String(500))
    # the gateway port of a mail resource
    listen_port: Mapped[int | None] = mapped_column(Integer)
    auth_scheme: Mapped[AuthScheme] = mapped_column(
        enum_column(AuthScheme, "egress_auth_scheme"), default=AuthScheme.NONE
    )
    auth_header: Mapped[str | None] = mapped_column(String(100))
    auth_prefix: Mapped[str | None] = mapped_column(String(100))
    secret_ref: Mapped[str | None] = mapped_column(String(100))
    access: Mapped[Access] = mapped_column(enum_column(Access, "egress_access"))
    # path prefixes the resource opens; empty opens every path
    paths: Mapped[list[str]] = mapped_column(ARRAY(String(255)), default=list, server_default="{}")
    # made by Yorath (the ``yorath`` resource): the admin may disable it, not change or remove it
    managed: Mapped[bool] = mapped_column(default=False, server_default=false())
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    # the catalog template it was made from; nothing follows the template afterwards
    template: Mapped[str | None] = mapped_column(String(63))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EgressRequest(UUIDPk, Base):
    """An address the runtime of a Namespace asked for and no resource describes."""

    __tablename__ = "egress_requests"
    __table_args__ = (UniqueConstraint("namespace_id", "host", "port"),)

    namespace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("namespaces.id"))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    protocol: Mapped[EgressProtocol] = mapped_column(
        enum_column(EgressProtocol, "egress_protocol"), default=EgressProtocol.HTTP
    )
    state: Mapped[RequestState] = mapped_column(enum_column(RequestState, "egress_request_state"))
    hits: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resource_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("egress_resources.id", ondelete="SET NULL")
    )
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.principal_id"))
