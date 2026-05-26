from datetime import datetime
from uuid import uuid4

from sqlmodel import Field, SQLModel, select

from ._base import utcnow


class User(SQLModel, table=True):
    __tablename__ = "users"

    id: str = Field(default_factory=lambda: uuid4().hex, primary_key=True)
    spotify_id: str = Field(unique=True, index=True)
    email: str = Field(index=True)
    display_name: str = Field(default="")
    is_admin: bool = Field(default=False)
    is_banned: bool = Field(default=False)
    can_use_until: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)
    last_seen_at: datetime = Field(default_factory=utcnow)

    @property
    def is_allowed(self) -> bool:
        if self.is_banned:
            return False
        if self.is_admin:
            return True
        return self.can_use_until is not None and self.can_use_until > utcnow()

    @classmethod
    async def by_spotify_id(cls, spotify_id: str, db) -> "User | None":
        result = await db.execute(select(cls).where(cls.spotify_id == spotify_id))
        return result.scalars().first()

    @classmethod
    async def by_email(cls, email: str, db) -> "User | None":
        result = await db.execute(select(cls).where(cls.email == email.lower()))
        return result.scalars().first()

    @classmethod
    async def upsert_from_spotify(cls, profile: dict, db) -> "User":
        email = (profile.get("email") or "").lower()
        user = await cls._find_or_claim(profile["id"], email, db)
        if not user:
            user = cls._create_from(profile, email)
            db.add(user)
        cls._update_from(user, profile, email)
        await db.commit()
        await db.refresh(user)
        return user

    @classmethod
    async def _find_or_claim(cls, spotify_id: str, email: str, db) -> "User | None":
        if user := await cls.by_spotify_id(spotify_id, db):
            return user
        if not email:
            return None
        pending = await cls.by_email(email, db)
        if pending and pending.spotify_id.startswith("pending:"):
            pending.spotify_id = spotify_id
            return pending
        return None

    @classmethod
    def _create_from(cls, profile: dict, email: str) -> "User":
        return cls(
            spotify_id=profile["id"],
            email=email,
            display_name=profile.get("display_name") or "",
            is_admin=cls._is_seed_admin(email),
        )

    @staticmethod
    def _update_from(user: "User", profile: dict, email: str) -> None:
        user.last_seen_at = utcnow()
        if email and not user.email.startswith("pending"):
            user.email = email
        if profile.get("display_name"):
            user.display_name = profile["display_name"]
        if User._is_seed_admin(email):
            user.is_admin = True

    @staticmethod
    def _is_seed_admin(email: str) -> bool:
        from os import environ

        return bool(email) and email == environ.get("ADMIN_EMAIL", "").lower()

    @classmethod
    async def all(cls, db) -> list["User"]:
        result = await db.execute(select(cls).order_by(cls.created_at.desc()))
        return result.scalars().all()
