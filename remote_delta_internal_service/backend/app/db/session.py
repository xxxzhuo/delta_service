"""Database session helpers for the repair request MVP.

The MVP uses SQLite by default so it can be started on a fresh machine without
extra infrastructure. The helpers in this module hide engine creation and allow
integration tests to swap databases by resetting cached state.
"""

from __future__ import annotations

import csv
import contextlib
import json
from functools import lru_cache
from pathlib import Path
import threading
from typing import Generator

from sqlalchemy import JSON, DateTime, create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import get_settings


class Base(DeclarativeBase):
    """Base declarative model for all database tables."""


_csv_lock = threading.RLock()
_csv_loading = False
_csv_loaded = False


def _business_csv_enabled() -> bool:
    return get_settings().business_data.provider == 'csv'


@lru_cache(maxsize=1)
def get_engine():
    """Create and cache the SQLAlchemy engine used by the API and worker."""

    settings = get_settings()
    database_url = 'sqlite://' if settings.business_data.provider == 'csv' else settings.database.url
    is_sqlite = database_url.startswith('sqlite')
    connect_args = {'check_same_thread': False, 'timeout': 30} if is_sqlite else {}
    engine_kwargs = {
        'echo': settings.database.echo_sql,
        'future': True,
        'connect_args': connect_args,
    }
    if settings.business_data.provider == 'csv':
        engine_kwargs['poolclass'] = StaticPool
    engine = create_engine(database_url, **engine_kwargs)
    if is_sqlite:
        @event.listens_for(engine, 'connect')
        def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            if settings.business_data.provider != 'csv':
                cursor.execute('PRAGMA journal_mode=WAL')
            cursor.execute('PRAGMA synchronous=NORMAL')
            cursor.execute('PRAGMA busy_timeout=30000')
            cursor.close()
    return engine


@lru_cache(maxsize=1)
def get_session_factory() -> sessionmaker[Session]:
    """Return the shared session factory bound to the current engine."""

    return sessionmaker(bind=get_engine(), autoflush=False, autocommit=False, future=True)


def _csv_path_for_table(table_name: str) -> Path:
    return Path(get_settings().business_data.dir) / f'{table_name}.csv'


@contextlib.contextmanager
def _business_csv_file_lock():
    data_dir = Path(get_settings().business_data.dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    lock_path = data_dir / '.business-csv.lock'
    with _csv_lock, lock_path.open('a+', encoding='utf-8') as handle:
        try:
            import fcntl  # type: ignore[import-not-found]
        except ImportError:
            yield
            return
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _table_columns(table) -> list[str]:
    return [column.name for column in table.columns]


def _serialize_csv_value(value) -> str:
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    if hasattr(value, 'strftime'):
        return value.strftime('%Y-%m-%d %H:%M:%S.%f')
    return str(value)


def _parse_csv_value(column, value: str):
    if value == '':
        return None if column.nullable else column.default.arg if getattr(column.default, 'is_scalar', False) else ''
    if isinstance(column.type, JSON):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return {} if value.strip().startswith('{') else []
    if isinstance(column.type, DateTime):
        from datetime import datetime

        for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S'):
            try:
                return datetime.strptime(value, fmt)
            except ValueError:
                continue
        return datetime.fromisoformat(value)
    python_type = None
    with contextlib.suppress(Exception):
        python_type = column.type.python_type
    if python_type is int:
        return int(float(value))
    if python_type is float:
        return float(value)
    return value


def _ensure_csv_headers(model_base) -> None:
    data_dir = Path(get_settings().business_data.dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    for table in model_base.metadata.sorted_tables:
        path = _csv_path_for_table(table.name)
        if not path.exists():
            with path.open('w', encoding='utf-8-sig', newline='') as handle:
                csv.DictWriter(handle, fieldnames=_table_columns(table)).writeheader()


def load_business_csv(model_base) -> None:
    """Load CSV business-state files into the in-memory ORM database."""

    global _csv_loaded
    global _csv_loading
    if not _business_csv_enabled():
        return
    if _csv_loaded:
        return
    _ensure_csv_headers(model_base)
    with _business_csv_file_lock():
        _csv_loading = True
        try:
            with get_session_factory()() as session:
                for table in model_base.metadata.sorted_tables:
                    path = _csv_path_for_table(table.name)
                    if not path.exists():
                        continue
                    model = None
                    for mapper in model_base.registry.mappers:
                        if mapper.local_table.name == table.name:
                            model = mapper.class_
                            break
                    if model is None:
                        continue
                    with path.open('r', encoding='utf-8-sig', newline='') as handle:
                        reader = csv.DictReader(handle)
                        for row in reader:
                            payload = {}
                            for column in table.columns:
                                if column.name in row:
                                    payload[column.name] = _parse_csv_value(column, row[column.name])
                            session.add(model(**payload))
                session.commit()
                _csv_loaded = True
        finally:
            _csv_loading = False


def export_business_csv(model_base) -> None:
    """Persist all ORM business tables to CSV using atomic file replacement."""

    if not _business_csv_enabled() or _csv_loading:
        return
    data_dir = Path(get_settings().business_data.dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    engine = get_engine()
    with _business_csv_file_lock(), engine.connect() as conn:
        for table in model_base.metadata.sorted_tables:
            columns = _table_columns(table)
            rows = conn.execute(table.select().order_by(*table.primary_key.columns)).mappings().all()
            path = _csv_path_for_table(table.name)
            tmp_path = path.with_suffix(path.suffix + '.tmp')
            with tmp_path.open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=columns)
                writer.writeheader()
                for row in rows:
                    writer.writerow({column: _serialize_csv_value(row.get(column)) for column in columns})
            tmp_path.replace(path)


@event.listens_for(Session, 'after_commit')
def _export_csv_after_commit(session: Session) -> None:
    if not _business_csv_enabled() or _csv_loading:
        return
    if session.get_bind() is not get_engine():
        return
    from app.models.entities import Base as ModelBase

    export_business_csv(ModelBase)


def reset_db_cache() -> None:
    """Clear cached engine/session factory so tests can rebind to a temp DB."""

    global _csv_loaded
    _csv_loaded = False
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

    if not inspector.has_table('decision_audit_records'):
        from app.models.entities import DecisionAuditRecord

        DecisionAuditRecord.__table__.create(bind=engine, checkfirst=True)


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
    load_business_csv(ModelBase)
