from datetime import datetime
from uuid import uuid4

from sqlmodel import Field, SQLModel, select

from ._base import utcnow


class SkipVote(SQLModel, table=True):
    __tablename__ = "skip_votes"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    queue_id: str = Field(foreign_key="queues.id", index=True)
    track_uri: str = Field(index=True)
    voter_fingerprint: str = Field(default="", index=True)
    voted_at: datetime = Field(default_factory=utcnow)
    skip_triggered: bool = Field(
        default=False
    )  # set on the vote that tips the threshold
    triggered_at: datetime | None = Field(default=None)

    @classmethod
    async def cast(
        cls, queue_id: str, track_uri: str, fingerprint: str, db
    ) -> tuple[bool, int]:
        if not fingerprint:
            return False, await cls.count(queue_id, track_uri, db)
        existing = await db.execute(
            select(cls).where(
                cls.queue_id == queue_id,
                cls.track_uri == track_uri,
                cls.voter_fingerprint == fingerprint,
            )
        )
        if existing.scalars().first():
            return False, await cls.count(queue_id, track_uri, db)
        db.add(
            cls(queue_id=queue_id, track_uri=track_uri, voter_fingerprint=fingerprint)
        )
        await db.commit()
        return True, await cls.count(queue_id, track_uri, db)

    @classmethod
    async def count(cls, queue_id: str, track_uri: str, db) -> int:
        from sqlalchemy import func

        result = await db.execute(
            select(func.count())
            .select_from(cls)
            .where(cls.queue_id == queue_id, cls.track_uri == track_uri)
        )
        return result.scalar() or 0

    @classmethod
    async def skip_already_triggered(cls, queue_id: str, track_uri: str, db) -> bool:
        result = await db.execute(
            select(cls)
            .where(
                cls.queue_id == queue_id,
                cls.track_uri == track_uri,
                cls.skip_triggered.is_(True),
            )
            .limit(1)
        )
        return result.scalars().first() is not None

    @classmethod
    async def mark_triggered(cls, queue_id: str, track_uri: str, db) -> None:
        result = await db.execute(
            select(cls)
            .where(cls.queue_id == queue_id, cls.track_uri == track_uri)
            .order_by(cls.voted_at.desc())
            .limit(1)
        )
        vote = result.scalars().first()
        if vote:
            vote.skip_triggered = True
            vote.triggered_at = utcnow()
            await db.commit()

    @classmethod
    async def recent_triggered(cls, db, limit: int = 50) -> list["SkipVote"]:
        result = await db.execute(
            select(cls)
            .where(cls.skip_triggered.is_(True))
            .order_by(cls.triggered_at.desc())
            .limit(limit)
        )
        return result.scalars().all()
