"""SQLAlchemy 2.0 database engine, session factory, SQLite WAL tuning, and timezone helpers."""
from __future__ import annotations

from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar
from zoneinfo import ZoneInfo

from sqlalchemy import MetaData, create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings

T = TypeVar("T")

UTC = timezone.utc
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def utc_now() -> datetime:
    return datetime.now(UTC)


def utc_iso(dt: datetime | None = None) -> str:
    value = dt or utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def shanghai_today(dt: datetime | None = None) -> str:
    return (dt or utc_now()).astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d")


NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base declarative class portable across SQLite and PostgreSQL."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite:")


def _ensure_sqlite_dir(url: str) -> None:
    if not _is_sqlite(url):
        return
    if ":memory:" in url:
        return
    raw_path = url.replace("sqlite:///", "", 1).split("?", 1)[0]
    if raw_path:
        Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


engine: Engine
SessionLocal: sessionmaker[Session]


def configure_engine(database_url: str | None = None) -> Engine:
    global engine, SessionLocal

    url = database_url or get_settings().database_url
    _ensure_sqlite_dir(url)

    engine_kwargs: dict = {
        "future": True,
        "pool_pre_ping": True,
    }
    if _is_sqlite(url):
        engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}

    new_engine = create_engine(url, **engine_kwargs)

    @event.listens_for(new_engine, "connect")
    def _configure_sqlite_pragmas(dbapi_conn, _connection_record) -> None:
        if _is_sqlite(url):
            # Disable pysqlite implicit BEGIN so reads do not hold write locks and
            # atomic_write_tx can explicitly enter BEGIN IMMEDIATE.
            dbapi_conn.isolation_level = None
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA temp_store=MEMORY")
            cursor.close()

    engine = new_engine
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )
    return engine


configure_engine()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def atomic_write_tx(db: Session) -> Iterator[Session]:
    if db.info.get("_in_atomic_tx"):
        with db.begin_nested():
            yield db
        return

    is_sqlite = db.bind is not None and db.bind.dialect.name == "sqlite"
    db.info["_in_atomic_tx"] = True
    try:
        if is_sqlite:
            db.execute(text("BEGIN IMMEDIATE"))
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.info["_in_atomic_tx"] = False


async def run_in_db(fn: Callable[[Session], T]) -> T:
    def _runner() -> T:
        with SessionLocal() as db:
            return fn(db)

    return await run_in_threadpool(_runner)
