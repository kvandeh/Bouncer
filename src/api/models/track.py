import json
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlmodel import Field, SQLModel, select

from ._base import utcnow

if TYPE_CHECKING:
    from api.modules.spotify import SpotifyClient


class Track(SQLModel, table=True):
    __tablename__ = "tracks"

    id: str = Field(primary_key=True)  # Spotify URI
    title: str
    artists: str = Field(default="[]")
    cover_url: str = Field(default="")
    preview_url: str = Field(default="")
    genres: str = Field(default="[]")
    lastfm_tags: str = Field(default="[]")
    audio_features: str = Field(
        default="{}"
    )  # JSON: energy, danceability, valence, tempo
    blurb: str = Field(default="")
    embedding: str = Field(default="")
    audio_embedding: str = Field(default="")
    fetched_at: datetime = Field(default_factory=utcnow)

    @classmethod
    async def get_or_fetch(cls, track_id: str, spotify: "SpotifyClient", db) -> "Track":
        result = await db.execute(select(cls).where(cls.id == track_id))
        if track := result.scalars().first():
            return track
        return await cls._fetch(track_id, spotify, db)

    @classmethod
    async def _fetch(cls, track_id: str, spotify: "SpotifyClient", db) -> "Track":
        from api.modules.embeddings import embed, serialize
        from api.modules.filter import build_track_doc, generate_track_blurb
        from api.modules.lastfm import get_track_tags

        raw = await spotify.get_track(track_id)
        genres = (
            await spotify.get_artist_genres(raw["artist_ids"][0])
            if raw["artist_ids"]
            else []
        )
        tags = await get_track_tags(raw["name"], next(iter(raw["artists"]), ""))
        audio = await spotify.get_audio_features(track_id)
        blurb = await generate_track_blurb(raw["name"], raw["artists"])
        doc = build_track_doc(raw["name"], raw["artists"], genres, tags, blurb)
        values = {
            "id": track_id,
            "title": raw["name"],
            "artists": json.dumps(raw["artists"]),
            "cover_url": raw["cover"],
            "preview_url": raw.get("preview_url", ""),
            "genres": json.dumps(genres),
            "lastfm_tags": json.dumps(tags),
            "audio_features": json.dumps(audio),
            "blurb": blurb,
            "embedding": serialize(await embed(doc)),
            "audio_embedding": "",
            "fetched_at": utcnow(),
        }
        stmt = (
            pg_insert(cls)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["id"])
        )
        await db.execute(stmt)
        await db.commit()
        result = await db.execute(select(cls).where(cls.id == track_id))
        return result.scalars().one()
