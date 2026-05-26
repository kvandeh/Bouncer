from datetime import datetime
from typing import ClassVar
from uuid import uuid4

from sqlmodel import Field, SQLModel, select

from ._base import utcnow


class InstructionCache(SQLModel, table=True):
    __tablename__ = "instruction_cache"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    prompt: str = Field(index=True)
    prompt_lower: str = Field(index=True)
    expanded: str
    negative: str = Field(default="")
    filters_json: str
    embedding: str
    neg_embedding: str = Field(default="")
    exemplars: str = Field(default="[]")
    hit_count: int = Field(default=0)
    created_at: datetime = Field(default_factory=utcnow)
    last_hit_at: datetime = Field(default_factory=utcnow)

    SIMILARITY_THRESHOLD: ClassVar[float] = 0.95

    @classmethod
    async def lookup(
        cls, prompt: str, prompt_embedding: list[float], db
    ) -> "InstructionCache | None":
        if hit := await cls._exact_match(prompt, db):
            return await cls._record_hit(hit, db)
        return await cls._semantic_match(prompt_embedding, db)

    @classmethod
    async def _exact_match(cls, prompt: str, db) -> "InstructionCache | None":
        result = await db.execute(
            select(cls).where(cls.prompt_lower == prompt.strip().lower())
        )
        return result.scalars().first()

    @classmethod
    async def _semantic_match(
        cls, prompt_embedding: list[float], db
    ) -> "InstructionCache | None":
        from api.modules.embeddings import cosine_similarity, deserialize

        all_rows = (await db.execute(select(cls))).scalars().all()
        best, best_score = None, 0.0
        for row in all_rows:
            score = cosine_similarity(prompt_embedding, deserialize(row.embedding))
            if score > best_score:
                best, best_score = row, score
        return (
            await cls._record_hit(best, db)
            if best and best_score >= cls.SIMILARITY_THRESHOLD
            else None
        )

    @classmethod
    async def _record_hit(cls, row: "InstructionCache", db) -> "InstructionCache":
        row.hit_count += 1
        row.last_hit_at = utcnow()
        await db.commit()
        return row

    @classmethod
    async def store(
        cls,
        *,
        prompt: str,
        expanded: str,
        negative: str,
        filters_json: str,
        embedding: str,
        neg_embedding: str,
        exemplars: str,
        db,
    ) -> "InstructionCache":
        row = cls(
            prompt=prompt,
            prompt_lower=prompt.strip().lower(),
            expanded=expanded,
            negative=negative,
            filters_json=filters_json,
            embedding=embedding,
            neg_embedding=neg_embedding,
            exemplars=exemplars,
        )
        db.add(row)
        await db.commit()
        return row
