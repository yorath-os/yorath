"""The Namespace of a request: header ``X-Yorath-Namespace`` (``default`` when absent).

The core checks membership: a user without one gets 403 and sees nothing of the Namespace. The
global ``owner`` has the rights of ``admin`` in every Namespace and needs no membership.
"""

import uuid
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from yorath.control.identity.deps import CurrentUser, Db
from yorath.control.model import DEFAULT_NAMESPACE, Namespace, NamespaceRole, User
from yorath.enforcement.namespaces import namespace_roles

NAMESPACE_HEADER = "X-Yorath-Namespace"


@dataclass(frozen=True)
class RequestScope:
    namespace: Namespace
    user: User
    roles: frozenset[str]

    @property
    def namespace_id(self) -> uuid.UUID:
        return self.namespace.id

    @property
    def is_owner(self) -> bool:
        return self.user.role == "owner"

    def has(self, *roles: str) -> bool:
        return bool(self.roles & set(roles))

    def audit_fields(self) -> dict[str, Any]:
        return {"namespace_id": self.namespace.id, "actor_principal_id": self.user.id}


def require_role(scope: RequestScope, roles: Iterable[str]) -> None:
    """403 unless the user has one of the roles in the Namespace (the owner has them all)."""
    if not scope.has(*roles):
        raise HTTPException(403, detail="forbidden")


async def scope_for(session: AsyncSession, user: User, name: str) -> RequestScope:
    ns = await session.scalar(select(Namespace).where(Namespace.name == name))
    roles = await namespace_roles(session, user, ns.id) if ns is not None else None
    if ns is None or roles is None or (not ns.enabled and user.role != "owner"):
        # a missing and a closed Namespace answer alike for a member
        raise HTTPException(
            404 if user.role == "owner" and ns is None else 403,
            detail="namespace_not_found" if user.role == "owner" else "forbidden",
        )
    return RequestScope(ns, user, roles)


async def request_scope(request: Request, user: CurrentUser, db: Db) -> RequestScope:
    return await scope_for(db, user, request.headers.get(NAMESPACE_HEADER) or DEFAULT_NAMESPACE)


NsScope = Annotated[RequestScope, Depends(request_scope)]


def namespace_role(*roles: str) -> Callable[..., Coroutine[Any, Any, RequestScope]]:
    async def check(scope: NsScope) -> RequestScope:
        require_role(scope, roles)
        return scope

    return check


NsAdmin = Annotated[RequestScope, Depends(namespace_role(NamespaceRole.ADMIN))]
NsEditor = Annotated[
    RequestScope, Depends(namespace_role(NamespaceRole.ADMIN, NamespaceRole.EDITOR))
]
