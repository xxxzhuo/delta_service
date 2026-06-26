from __future__ import annotations

from types import SimpleNamespace

from app.core.env_overrides import apply_env_overrides
from app.services import delta_reference_data
from app.services.delta_reference_data import DeltaReferenceDataService


def test_jdy_snapshot_db_path_env_override(monkeypatch) -> None:
    raw = {'jiandaoyun': {'local_db_path': '/data/full.db'}}
    monkeypatch.delenv('JDY_LOCAL_DB_PATH', raising=False)
    monkeypatch.setenv('JDY_SNAPSHOT_DB_PATH', '/data/snapshot.db')

    updated = apply_env_overrides(raw)

    assert updated['jiandaoyun']['local_db_path'] == '/data/full.db'
    assert updated['jiandaoyun']['snapshot_db_path'] == '/data/snapshot.db'


def test_sqlite_reference_provider_prefers_snapshot_db_path(monkeypatch) -> None:
    used_paths: list[str] = []

    class FakeProvider:
        def __init__(self, db_path: str) -> None:
            used_paths.append(db_path)

        def current_snapshot(self):
            return {'snapshot': True}

    monkeypatch.setattr(delta_reference_data, 'SqliteJiandaoyunReferenceDataProvider', FakeProvider)
    settings = SimpleNamespace(
        delta_processor=SimpleNamespace(
            reference_data_provider='jiandaoyun_sqlite',
            refresh_interval_seconds=0,
        ),
        jiandaoyun=SimpleNamespace(
            local_db_path='/data/full.db',
            snapshot_db_path='/data/snapshot.db',
        ),
    )

    snapshot = DeltaReferenceDataService(settings).current_snapshot()

    assert snapshot == {'snapshot': True}
    assert used_paths == ['/data/snapshot.db']
