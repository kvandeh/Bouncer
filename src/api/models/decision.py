import json
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlmodel import Field, Relationship, SQLModel

from ._base import utcnow

if TYPE_CHECKING:
    from .queue import Queue
    from .track import Track


class Decision(SQLModel, table=True):
    __tablename__ = "decisions"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    queue_id: str = Field(foreign_key="queues.id", index=True)
    track_id: str = Field(foreign_key="tracks.id", index=True)
    instruction_id: str | None = Field(
        default=None, foreign_key="instructions.id", index=True
    )
    requester_user_id: str | None = Field(
        default=None, foreign_key="users.id", index=True
    )
    requester_fingerprint: str = Field(default="", index=True)

    track_title: str = Field(default="")
    track_artists: str = Field(default="")
    track_cover: str = Field(default="")

    allowed: bool
    similarity: float = Field(default=0.0)
    embed_score: float = Field(default=0.0)
    tag_score: float = Field(default=0.0)
    audio_score: float = Field(default=0.0)
    gpt_score: float = Field(default=0.0)
    reason: str = Field(default="")

    decided_at: datetime = Field(default_factory=utcnow, index=True)
    host_override: bool = Field(default=False)
    overridden_at: datetime | None = Field(default=None)
    overridden_by_user_id: str | None = Field(default=None, foreign_key="users.id")

    queue: "Queue" = Relationship(back_populates="decisions")

    @classmethod
    def log(
        cls,
        queue: "Queue",
        track: "Track",
        allowed: bool,
        reason: str,
        similarity: float,
        *,
        instruction_id: str | None = None,
        requester_user_id: str | None = None,
        requester_fingerprint: str = "",
        embed_score: float = 0.0,
        tag_score: float = 0.0,
        audio_score: float = 0.0,
        gpt_score: float = 0.0
    ) -> "Decision":
        artists = ", ".join(json.loads(track.artists)) if track.artists else ""
        return cls(
            queue_id=queue.id,
            track_id=track.id,
            instruction_id=instruction_id,
            requester_user_id=requester_user_id,
            requester_fingerprint=requester_fingerprint,
            track_title=track.title,
            track_artists=artists,
            track_cover=track.cover_url,
            allowed=allowed,
            reason=reason,
            similarity=similarity,
            embed_score=embed_score,
            tag_score=tag_score,
            audio_score=audio_score,
            gpt_score=gpt_score,
        )
