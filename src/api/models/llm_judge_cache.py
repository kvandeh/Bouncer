from datetime import datetime

from sqlmodel import Field, SQLModel, select

from ._base import utcnow


class LLMJudgeCache(SQLModel, table=True):
    __tablename__ = "llm_judge_cache"

    instruction_id: str = Field(foreign_key="instructions.id", primary_key=True)
    track_id: str = Field(foreign_key="tracks.id", primary_key=True)
    fits: bool
    judged_at: datetime = Field(default_factory=utcnow)

    @classmethod
    async def lookup(cls, instruction_id: str, track_id: str, db) -> "bool | None":
        result = await db.execute(
            select(cls).where(
                cls.instruction_id == instruction_id, cls.track_id == track_id
            )
        )
        row = result.scalars().first()
        return row.fits if row else None

    @classmethod
    async def store(cls, instruction_id: str, track_id: str, fits: bool, db) -> None:
        db.add(cls(instruction_id=instruction_id, track_id=track_id, fits=fits))
        await db.commit()
