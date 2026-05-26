import os
import re
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import SQLModel

_raw_url = os.environ.get("DATABASE_URL", "sqlite+aiosqlite:///./data.db")
IS_SQLITE = _raw_url.startswith("sqlite")

# asyncpg rejects libpq-only query params; strip them before passing the URL through.
_LIBPQ_STRIP = {
    "sslmode",
    "channel_binding",
    "connect_timeout",
    "application_name",
    "options",
}

if IS_SQLITE:
    DATABASE_URL = _raw_url
    _connect_args: dict = {"check_same_thread": False}
else:
    _parsed = urlparse(re.sub(r"^postgres(ql)?://", "postgresql+asyncpg://", _raw_url))
    _qs = parse_qs(_parsed.query, keep_blank_values=True)
    _sslmode = (_qs.pop("sslmode", [None])[0] or "").lower()
    for _k in _LIBPQ_STRIP:
        _qs.pop(_k, None)
    DATABASE_URL = urlunparse(
        _parsed._replace(query=urlencode({k: v[0] for k, v in _qs.items()}))
    )
    _connect_args = {"ssl": "require"} if _sslmode not in ("", "disable") else {}

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    connect_args=_connect_args,
    pool_pre_ping=True,
    pool_recycle=300,
)

AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session


async def _existing_columns(conn, table_name: str) -> set[str]:
    if IS_SQLITE:
        rows = await conn.execute(text(f"PRAGMA table_info({table_name})"))
        return {row[1] for row in rows}
    rows = await conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = :t"
        ),
        {"t": table_name},
    )
    return {row[0] for row in rows}


async def _migrate(conn) -> None:
    dialect = engine.dialect
    for table in SQLModel.metadata.sorted_tables:
        existing = await _existing_columns(conn, table.name)
        for col in table.columns:
            if col.name in existing:
                continue
            type_str = col.type.compile(dialect=dialect)
            default = ""
            if col.default and not callable(col.default.arg):
                default = f" DEFAULT {col.default.arg!r}"
            await conn.execute(
                text(
                    f"ALTER TABLE {table.name} ADD COLUMN {col.name} {type_str}{default}"
                )
            )


async def init_db() -> None:
    import api.models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
        await _migrate(conn)
