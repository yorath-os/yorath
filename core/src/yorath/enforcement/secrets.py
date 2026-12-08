"""Secret store contract (§6: built-in, Vault-compatible shape) and the Postgres implementation.

Values are encrypted with Fernet using ``YORATH_SECRET_KEY``; without the key the store is
unavailable
and nothing is stored in plain text. Vault / OpenBao is another implementation of the same contract.
"""

from typing import Protocol

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from yorath.control.model import Secret
from yorath.db import utcnow


class SecretStoreUnavailable(RuntimeError):
    pass


class SecretStore(Protocol):
    async def put(self, name: str, value: str) -> None: ...

    async def get(self, name: str) -> str | None: ...

    async def delete(self, name: str) -> None: ...

    async def names(self) -> list[str]: ...


class DbSecretStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], key: str | None) -> None:
        self._sessions = sessions
        self._fernet = Fernet(key.encode()) if key else None

    @property
    def available(self) -> bool:
        return self._fernet is not None

    def _f(self) -> Fernet:
        if self._fernet is None:
            raise SecretStoreUnavailable(
                "YORATH_SECRET_KEY is not set: the secret store is unavailable"
            )
        return self._fernet

    async def put(self, name: str, value: str) -> None:
        async with self._sessions() as session:
            await self.stage_put(session, name, value)
            await session.commit()

    async def stage_put(self, session: AsyncSession, name: str, value: str) -> None:
        """Write within the caller's transaction, serializing concurrent writes to this name."""
        token = self._f().encrypt(value.encode()).decode()
        statement = insert(Secret).values(name=name, ciphertext=token)
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[Secret.name],
                set_={"ciphertext": statement.excluded.ciphertext, "updated_at": utcnow()},
            )
        )

    async def get(self, name: str) -> str | None:
        f = self._f()
        async with self._sessions() as s:
            row = await s.scalar(select(Secret).where(Secret.name == name))
        if row is None:
            return None
        try:
            return f.decrypt(row.ciphertext.encode()).decode()
        except InvalidToken as exc:
            raise SecretStoreUnavailable(
                f"secret {name!r} is encrypted with a different key"
            ) from exc

    async def stage_delete(self, session: AsyncSession, name: str) -> None:
        """Delete within the caller's transaction."""
        row = await session.scalar(select(Secret).where(Secret.name == name))
        if row is not None:
            await session.delete(row)

    async def delete(self, name: str) -> None:
        async with self._sessions() as s:
            row = await s.scalar(select(Secret).where(Secret.name == name))
            if row is not None:
                await s.delete(row)
                await s.commit()

    async def names(self) -> list[str]:
        async with self._sessions() as s:
            return list((await s.scalars(select(Secret.name).order_by(Secret.name))).all())
