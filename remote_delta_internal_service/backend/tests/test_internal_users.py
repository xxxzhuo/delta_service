from __future__ import annotations

from types import SimpleNamespace

from app.core.config import build_public_runtime_config
from app.services import internal_users


def setup_function() -> None:
    internal_users.reset_internal_user_cache()


def test_pinyin_account_generation_and_admin_user() -> None:
    assert internal_users._pinyin_userid('李四') == 'lisi'
    assert internal_users._pinyin_userid('王-五') == 'wangwu'
    assert internal_users._static_admin().userid == 'zhangjunbao'
    assert internal_users._static_admin().roles == ['admin']
    assert internal_users._static_admin().password == '123456'


def test_dynamic_engineers_are_unique_and_exclude_zhang_junbao(monkeypatch) -> None:
    monkeypatch.setattr('app.services.engineer_identity.list_engineer_identities_from_db', lambda _settings: [])
    monkeypatch.setattr(
        internal_users,
        '_load_engineer_names',
        lambda _settings: ['王维', '王伟', '李四', '张君宝'],
    )

    users = internal_users.list_internal_users(SimpleNamespace())
    engineers = [user for user in users if user.has_role('engineer')]

    assert [user.name for user in engineers] == ['李四', '王伟', '王维']
    assert [user.userid for user in engineers] == ['lisi', 'wangwei', 'wangwei2']
    assert all(user.password == '123456' for user in engineers)
    assert all(user.name != '张君宝' for user in engineers)


def test_lookup_by_userid_and_name_uses_dynamic_directory(monkeypatch) -> None:
    monkeypatch.setattr('app.services.engineer_identity.list_engineer_identities_from_db', lambda _settings: [])
    monkeypatch.setattr(internal_users, '_load_engineer_names', lambda _settings: ['李四'])

    settings = SimpleNamespace()

    assert internal_users.find_internal_user(settings, 'zhangjunbao').name == '张君宝'
    assert internal_users.find_internal_user(settings, 'lisi').name == '李四'
    assert internal_users.find_internal_user_by_name(settings, '李四', role='engineer').userid == 'lisi'
    assert internal_users.find_internal_user_by_name(settings, '张君宝', role='engineer') is None


def test_runtime_config_does_not_expose_internal_users() -> None:
    settings = SimpleNamespace(
        server=SimpleNamespace(
            public_origin='https://example.test',
            client_origin='https://example.test',
            api_base_url='https://example.test/api',
            ops_base_url='https://example.test/ops',
            admin_base_url='https://example.test/admin',
            engineer_base_url='https://example.test/engineer',
            customer_base_url='https://example.test/customer',
            review_entry_url='https://example.test/admin/#reviews',
        ),
        admin_filters=SimpleNamespace(
            request_statuses=['SUBMITTED'],
            work_order_statuses=['DISPATCHED'],
        ),
        delta_processor=SimpleNamespace(
            enabled=True,
            mode='delta',
            require_vehicle_plate=True,
        ),
    )

    assert build_public_runtime_config(settings)['internalUsers'] == []
