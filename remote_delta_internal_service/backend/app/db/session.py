"""Database session helpers for the repair request MVP.

The MVP uses SQLite by default so it can be started on a fresh machine without
extra infrastructure. The helpers in this module hide engine creation and allow
integration tests to swap databases by resetting cached state.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Base declarative model for all database tables."""


@lru_cache(maxsize=1)
def get_engine():
    """Create and cache the SQLAlchemy engine used by the API and worker."""

    settings = get_settings()
    is_sqlite = settings.database.url.startswith('sqlite')
    connect_args = {'check_same_thread': False, 'timeout': 30} if is_sqlite else {}
    engine = create_engine(settings.database.url, echo=settings.database.echo_sql, future=True, connect_args=connect_args)
    if is_sqlite:
        @event.listens_for(engine, 'connect')
        def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute('PRAGMA journal_mode=WAL')
            cursor.execute('PRAGMA synchronous=NORMAL')
            cursor.execute('PRAGMA busy_timeout=30000')
            cursor.close()
    return engine


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Return the shared session factory bound to the current engine."""

    return sessionmaker(bind=get_engine(), autoflush=False, autocommit=False, future=True)


def reset_db_cache() -> None:
    """Clear cached engine/session factory so tests can rebind to a temp DB."""

    get_session_factory.cache_clear()
    engine = None
    try:
        engine = get_engine()
    finally:
        get_engine.cache_clear()
    if engine is not None:
        engine.dispose()


def get_db_session() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a database session per request."""

    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def _sqlite_column_names(table_name: str) -> set[str]:
    """Return current SQLite column names for one table.

    SQLite `create_all()` creates missing tables but does not alter existing
    ones. We query `PRAGMA table_info` directly so startup can detect old local
    databases created before a new optional field was added.
    """

    engine = get_engine()
    with engine.connect() as conn:
        rows = conn.execute(text(f"PRAGMA table_info('{table_name}')")).mappings().all()
    return {str(row['name']) for row in rows}


def _apply_sqlite_compat_migrations() -> None:
    """Patch known safe SQLite schema drifts for persisted local MVP data.

    The deployment keeps using one persisted SQLite volume across container
    restarts. When a new nullable/defaulted field is added to SQLAlchemy models,
    `create_all()` does not backfill the existing table definition and requests
    can fail at runtime. This helper applies the smallest safe `ALTER TABLE`
    statements needed to keep old demo/local data volumes compatible.
    """

    settings = get_settings()
    if not settings.database.url.startswith('sqlite'):
        return

    engine = get_engine()
    inspector = inspect(engine)
    if not inspector.has_table('repair_requests'):
        return

    repair_request_columns = _sqlite_column_names('repair_requests')
    if 'service_suspension' not in repair_request_columns:
        with engine.begin() as conn:
            # Keep existing rows valid by defaulting historical records to
            # "not suspended", which matches pre-field behavior.
            conn.execute(
                text(
                    'ALTER TABLE repair_requests '
                    'ADD COLUMN service_suspension INTEGER NOT NULL DEFAULT 0'
                )
            )


def init_db() -> None:
    """Create database tables and apply lightweight local SQLite compatibility fixes.

    The MVP intentionally uses `create_all` to stay frictionless. Once the
    project evolves, this module can switch to Alembic without changing callers.
    Until then, startup also patches a small set of backward-compatible SQLite
    column additions so persisted local/demo volumes do not break after deploys.
    """

    from app.models.entities import Base as ModelBase

    engine = get_engine()
    ModelBase.metadata.create_all(bind=engine)
    _apply_sqlite_compat_migrations()
