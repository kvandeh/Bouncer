from sqlmodel import Field, SQLModel, select


class Setting(SQLModel, table=True):
    __tablename__ = "settings"

    key: str = Field(primary_key=True)
    value: str = Field(default="")

    @classmethod
    async def get(cls, key: str, db, default: str = "") -> str:
        result = await db.execute(select(cls).where(cls.key == key))
        row = result.scalars().first()
        return row.value if row else default

    @classmethod
    async def get_bool(cls, key: str, db, default: bool = False) -> bool:
        return (await cls.get(key, db, "1" if default else "0")) == "1"

    @classmethod
    async def get_int(cls, key: str, db, default: int = 0) -> int:
        try:
            return int(await cls.get(key, db, str(default)))
        except (ValueError, TypeError):
            return default

    @classmethod
    async def set(cls, key: str, value: str, db) -> None:
        result = await db.execute(select(cls).where(cls.key == key))
        row = result.scalars().first()
        if row:
            row.value = value
        else:
            db.add(cls(key=key, value=value))
        await db.commit()

    @classmethod
    async def increment(cls, key: str, db, by: int = 1) -> int:
        current = await cls.get_int(key, db, 0)
        new_val = current + by
        await cls.set(key, str(new_val), db)
        return new_val
