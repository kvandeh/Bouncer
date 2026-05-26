from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlmodel import Field, Relationship, SQLModel, select

from ._base import short_code, utcnow

if TYPE_CHECKING:
    from api.modules.spotify import SpotifyClient
    from .decision import Decision
    from .instruction import Instruction


class Queue(SQLModel, table=True):
    __tablename__ = "queues"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    url: str = Field(default_factory=short_code, unique=True, index=True)
    name: str | None = Field(default=None)
    user_id: str | None = Field(default=None, foreign_key="users.id", index=True)
    spotify_access_token: str
    spotify_refresh_token: str
    token_expires_at: float
    created_at: datetime = Field(default_factory=utcnow)
    expires_after: datetime = Field(
        default_factory=lambda: utcnow() + timedelta(hours=12)
    )

    force_login_override: str = Field(default="inherit")  # "on" | "off" | "inherit"
    cooldown_seconds: int = Field(default=0)  # 0 disables rate limit
    repeat_window_minutes: int = Field(default=0)  # 0 disables anti-repeat
    skip_vote_threshold: float = Field(
        default=0.0
    )  # 0 disables voting; otherwise fraction of active guests required
    broadcast_message: str = Field(default="")

    instructions: list["Instruction"] = Relationship(
        back_populates="queue", sa_relationship_kwargs={"cascade": "all, delete-orphan"}
    )
    decisions: list["Decision"] = Relationship(
        back_populates="queue", sa_relationship_kwargs={"cascade": "all, delete-orphan"}
    )

    @property
    def is_expired(self) -> bool:
        return utcnow() > self.expires_after

    @property
    def spotify(self) -> "SpotifyClient":
        from api.modules.spotify import SpotifyClient

        return SpotifyClient(self)

    @classmethod
    async def by_url(cls, url: str, db) -> "Queue":
        from fastapi import HTTPException

        result = await db.execute(select(cls).where(cls.url == url))
        queue = result.scalars().first()
        if not queue:
            raise HTTPException(404, "Queue not found.")
        if queue.is_expired:
            raise HTTPException(410, "This queue has expired.")
        return queue

    @classmethod
    async def by_session(cls, session: dict, db) -> "Queue":
        from fastapi import HTTPException

        queue_id = session.get("queue_id")
        if not queue_id:
            raise HTTPException(401, "Not authenticated.")
        result = await db.execute(select(cls).where(cls.id == queue_id))
        queue = result.scalars().first()
        if not queue or queue.is_expired:
            raise HTTPException(401, "Session expired. Please reconnect.")
        return queue

    async def latest_instruction(self, db) -> "Instruction | None":
        from .instruction import Instruction

        result = await db.execute(
            select(Instruction)
            .where(Instruction.queue_id == self.id)
            .order_by(Instruction.created_at.desc())
            .limit(1)
        )
        return result.scalars().first()

    async def recent_decisions(self, db, limit: int = 20) -> list["Decision"]:
        from .decision import Decision

        result = await db.execute(
            select(Decision)
            .where(Decision.queue_id == self.id)
            .order_by(Decision.decided_at.desc())
            .limit(limit)
        )
        return result.scalars().all()

    async def active_guest_count(self, db, within_minutes: int = 30) -> int:
        from sqlalchemy import distinct, func
        from .decision import Decision

        cutoff = utcnow() - timedelta(minutes=within_minutes)
        result = await db.execute(
            select(func.count(distinct(Decision.requester_fingerprint))).where(
                Decision.queue_id == self.id,
                Decision.decided_at >= cutoff,
                Decision.requester_fingerprint != "",
            )
        )
        return max(1, result.scalar() or 0)

    def votes_required(self, active_guests: int) -> int:
        if self.skip_vote_threshold <= 0:
            return 0
        return max(1, int(active_guests * self.skip_vote_threshold))
