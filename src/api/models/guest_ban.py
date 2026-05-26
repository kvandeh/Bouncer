from datetime import datetime
from uuid import uuid4

from sqlmodel import Field, SQLModel, select

from ._base import utcnow


class GuestBan(SQLModel, table=True):
    __tablename__ = "guest_bans"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    queue_id: str = Field(foreign_key="queues.id", index=True)
    identifier: str = Field(
        index=True
    )  # spotify_id when logged in, else guest session fingerprint
    reason: str = Field(default="")
    banned_at: datetime = Field(default_factory=utcnow)

    @classmethod
    async def is_banned(cls, queue_id: str, identifier: str, db) -> bool:
        if not identifier:
            return False
        result = await db.execute(
            select(cls).where(cls.queue_id == queue_id, cls.identifier == identifier)
        )
        return result.scalars().first() is not None

    @classmethod
    async def ban(cls, queue_id: str, identifier: str, reason: str, db) -> "GuestBan":
        if await cls.is_banned(queue_id, identifier, db):
            result = await db.execute(
                select(cls).where(
                    cls.queue_id == queue_id, cls.identifier == identifier
                )
            )
            return result.scalars().first()
        ban = cls(queue_id=queue_id, identifier=identifier, reason=reason)
        db.add(ban)
        await db.commit()
        return ban

    @classmethod
    async def for_queue(cls, queue_id: str, db) -> list["GuestBan"]:
        result = await db.execute(
            select(cls).where(cls.queue_id == queue_id).order_by(cls.banned_at.desc())
        )
        return result.scalars().all()
