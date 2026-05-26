import asyncio
import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlmodel import Field, Relationship, SQLModel

from ._base import utcnow

if TYPE_CHECKING:
    from .queue import Queue
    from .track import Track

EMBED_WEIGHT = 0.70
TAG_WEIGHT = 0.20
AUDIO_WEIGHT = 0.10

LO_AUTO_REJECT = 0.15
HI_AUTO_ACCEPT = 0.55


@dataclass
class DecisionResult:
    allowed: bool
    reason: str
    final: float = 0.0
    embed: float = 0.0
    tag: float = 0.0
    audio: float = 0.0

    @classmethod
    def reject(cls, reason: str) -> "DecisionResult":
        return cls(allowed=False, reason=reason)

    def with_decision(self, *, allowed: bool) -> "DecisionResult":
        return DecisionResult(
            allowed, self.reason, self.final, self.embed, self.tag, self.audio
        )


class _TrackView:
    def __init__(self, track: "Track"):
        self.tags = json.loads(track.genres) + json.loads(track.lastfm_tags)
        self.artist_str = (
            " ".join(json.loads(track.artists)).lower() if track.artists else ""
        )
        self.audio = json.loads(track.audio_features) if track.audio_features else {}


class Instruction(SQLModel, table=True):
    __tablename__ = "instructions"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    queue_id: str = Field(foreign_key="queues.id", index=True)
    prompt: str
    expanded_query: str = Field(default="")
    negative_query: str = Field(default="")
    hard_filters: str = Field(default="{}")
    embedding: str = Field(default="")
    neg_embedding: str = Field(default="")
    exemplars: str = Field(default="[]")
    threshold: float = Field(default=0.45)
    created_at: datetime = Field(default_factory=utcnow)

    queue: "Queue" = Relationship(back_populates="instructions")

    @classmethod
    async def create(
        cls, queue_id: str, prompt: str, threshold: float, db
    ) -> "Instruction":
        from api.models.instruction_cache import InstructionCache
        from api.modules.embeddings import embed

        prompt_vec = await embed(prompt)
        cached = await InstructionCache.lookup(prompt, prompt_vec, db)
        if cached:
            payload = cls._payload_from_cache(cached)
        else:
            payload = await cls._build_payload(prompt, db)
        return await cls._persist(queue_id, prompt, threshold, payload, db)

    @staticmethod
    def _payload_from_cache(cached) -> dict:
        return {
            "expanded": cached.expanded,
            "negative": cached.negative,
            "filters_json": cached.filters_json,
            "embedding": cached.embedding,
            "neg_embedding": cached.neg_embedding,
            "exemplars": cached.exemplars,
        }

    @classmethod
    async def _build_payload(cls, prompt: str, db) -> dict:
        from api.models.instruction_cache import InstructionCache
        from api.modules.embeddings import embed, serialize
        from api.modules.filter import expand_instruction, generate_exemplars

        expanded, negative, filters = await expand_instruction(prompt)
        exemplars = await generate_exemplars(prompt)
        centroid_vec = await cls._compute_centroid(expanded, exemplars)
        neg_vec = await embed(negative) if negative else []
        payload = {
            "expanded": expanded,
            "negative": negative,
            "filters_json": json.dumps(filters),
            "embedding": serialize(centroid_vec),
            "neg_embedding": serialize(neg_vec) if neg_vec else "",
            "exemplars": json.dumps(exemplars),
        }
        await InstructionCache.store(prompt=prompt, db=db, **payload)
        return payload

    @staticmethod
    async def _compute_centroid(expanded: str, exemplars: list[str]) -> list[float]:
        from api.modules.embeddings import embed, centroid

        text_vec = await embed(expanded)
        if not exemplars:
            return text_vec
        ex_vecs = await asyncio.gather(*(embed(e) for e in exemplars))
        return centroid([text_vec] + list(ex_vecs))

    @classmethod
    async def _persist(
        cls, queue_id: str, prompt: str, threshold: float, payload: dict, db
    ) -> "Instruction":
        instruction = cls(
            queue_id=queue_id,
            prompt=prompt,
            threshold=threshold,
            expanded_query=payload["expanded"],
            negative_query=payload["negative"],
            hard_filters=payload["filters_json"],
            embedding=payload["embedding"],
            neg_embedding=payload["neg_embedding"],
            exemplars=payload["exemplars"],
        )
        db.add(instruction)
        await db.commit()
        return instruction

    async def decide(self, track: "Track", db) -> DecisionResult:
        filters = json.loads(self.hard_filters)
        view = _TrackView(track)
        if rejection := self._hard_filter_rejection(filters, view):
            return rejection
        scores = self._compute_scores(filters, track, view)
        if scores.final < LO_AUTO_REJECT:
            return scores.with_decision(allowed=False)
        if scores.final > HI_AUTO_ACCEPT:
            return scores.with_decision(allowed=True)
        allowed = await self._llm_judge(track, db)
        return scores.with_decision(allowed=allowed)

    def _hard_filter_rejection(
        self, filters: dict, view: _TrackView
    ) -> DecisionResult | None:
        if rej := self._artist_rejection(filters, view):
            return rej
        if rej := self._required_tag_rejection(filters, view):
            return rej
        if filters.get("required_tags") or filters.get("required_artists"):
            return None
        if any(_tag_matches(it, view.tags) for it in filters.get("ideal_tags", [])):
            return None
        return self._excluded_genre_rejection(filters, view)

    def _artist_rejection(
        self, filters: dict, view: _TrackView
    ) -> DecisionResult | None:
        for ex in filters.get("excluded_artists", []):
            if ex and ex.lower() in view.artist_str:
                return DecisionResult.reject(f"Excluded artist: {ex}")
        req = [a.lower() for a in filters.get("required_artists", []) if a]
        if req and not any(a in view.artist_str for a in req):
            return DecisionResult.reject(f"Not in required artists: {', '.join(req)}")
        return None

    def _required_tag_rejection(
        self, filters: dict, view: _TrackView
    ) -> DecisionResult | None:
        req = [r for r in filters.get("required_tags", []) if r]
        if req and not any(_tag_matches(r, view.tags) for r in req):
            return DecisionResult.reject(f"Missing required genre: {', '.join(req)}")
        return None

    def _excluded_genre_rejection(
        self, filters: dict, view: _TrackView
    ) -> DecisionResult | None:
        for ex in filters.get("exclude_genres", []):
            e = ex.lower()
            if any(e in t.lower() for t in view.tags):
                return DecisionResult.reject(f"Excluded genre: {ex}")
        return None

    def _compute_scores(
        self, filters: dict, track: "Track", view: _TrackView
    ) -> DecisionResult:
        from api.modules.embeddings import cosine_similarity, deserialize
        from api.modules.filter import (
            audio_match_score,
            build_reason,
            tag_overlap_score,
        )

        embed_sim = cosine_similarity(
            deserialize(self.embedding), deserialize(track.embedding)
        )
        tag_sim, matched = tag_overlap_score(view.tags, filters.get("ideal_tags", []))
        audio = (
            audio_match_score(view.audio, filters.get("ideal_audio", {}))
            if view.audio
            else 0.5
        )
        final = EMBED_WEIGHT * embed_sim + TAG_WEIGHT * tag_sim + AUDIO_WEIGHT * audio
        reason = f"{build_reason(embed_sim, matched)} ({final:.0%})"
        return DecisionResult(
            allowed=False,
            reason=reason,
            final=final,
            embed=embed_sim,
            tag=tag_sim,
            audio=audio,
        )

    async def _llm_judge(self, track: "Track", db) -> bool:
        from api.models.llm_judge_cache import LLMJudgeCache
        from api.modules.filter import llm_judge_track

        cached = await LLMJudgeCache.lookup(self.id, track.id, db)
        if cached is not None:
            return cached
        fits = await llm_judge_track(
            self.prompt,
            track.title,
            json.loads(track.artists),
            json.loads(track.genres) + json.loads(track.lastfm_tags),
        )
        await LLMJudgeCache.store(self.id, track.id, fits, db)
        return fits


def _tag_matches(needle: str, haystack: list[str]) -> bool:
    from api.modules.filter import tag_matches

    return tag_matches(needle, haystack)
