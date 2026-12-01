from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import String, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.types import TypeDecorator
from ulid import ULID


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(ULID())


class UTCTime(TypeDecorator):
    impl = String(27)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Timestamp must include an offset")
        return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")

    def process_result_value(self, value, dialect):
        return datetime.fromisoformat(value) if value else None


def make_engine(url: str, cache_size_kb: int = 16000):
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and parsed.database not in (None, ":memory:"):
        Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(url)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def pragmas(connection, _):
            with_cursor = connection.cursor()
            try:
                for pragma in (
                    "busy_timeout=5000",
                    "journal_mode=WAL",
                    "synchronous=NORMAL",
                    "foreign_keys=ON",
                    "temp_store=MEMORY",
                    f"cache_size=-{cache_size_kb}",
                ):
                    with_cursor.execute(f"PRAGMA {pragma}")
            finally:
                with_cursor.close()

    return engine


def sessions(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def write_transaction(db: AsyncSession):
    # Start before any dependent reads to serialize batch/window/version decisions.
    dialect = db.get_bind().dialect.name
    try:
        if dialect == "sqlite":
            await db.execute(text("BEGIN IMMEDIATE"))
        elif dialect == "postgresql":
            await db.execute(text("SELECT pg_advisory_xact_lock(19027251)"))
        yield db
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
