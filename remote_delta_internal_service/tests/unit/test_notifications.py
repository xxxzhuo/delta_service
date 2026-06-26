"""Unit tests for notification provider switching."""

from __future__ import annotations

from app.core.config import MockPlan, Settings
from app.models.entities import RepairRequest
from app.services.notifications import NotificationService


class DummySession:
    """Small session stub that records added SQLAlchemy entities."""

    def __init__(self) -> None:
        self.items: list[object] = []

    def add(self, item: object) -> None:
        self.items.append(item)


def _build_settings(provider: str, *, send_key: str = '') -> Settings:
    return Settings.model_validate(
        {
            'app': {'name': 'repair-request-mvp'},
            'server': {
                'public_origin': 'http://testserver',
                'api_base_path': '/api',
                'ops_base_path': '/ops',
                'admin_base_path': '/admin',
                'engineer_base_path': '/engineer',
                'review_page_hash': '#reviews',
                'backend_host': '0.0.0.0',
                'backend_port': 18080,
                'ops_web_port': 18081,
                'caddy_http_port': 80,
                'caddy_https_port': 443,
            },
            'database': {'url': 'sqlite:///tmp.db', 'echo_sql': False},
            'storage': {'upload_dir': '/tmp/uploads', 'public_upload_path': '/public/uploads'},
            'security': {
                'jwt_secret': 'secret',
                'internal_users': [
                    {'userid': 'dispatch_admin', 'name': '调度员', 'role': 'dispatcher', 'password': 'dispatch'},
                ],
            },
            'wechat_miniprogram': {'app_id': 'x', 'app_secret': 'y'},
            'notifications': {'provider': provider, 'button_text': '立即处理'},
            'wecom': {},
            'serverchan': {'send_key': send_key, 'title_prefix': '[测试通知]'},
            'mock_processor': {
                'enabled': True,
                'plans': [
                    MockPlan(
                        plan_code='A',
                        title='方案A',
                        summary='摘要',
                        engineer_name='张工',
                        engineer_wecom_userid='zhanggong',
                        scheduled_at='2026-05-04 09:00:00',
                        task_content='检查设备',
                    ).model_dump()
                ],
            },
            'worker': {'poll_interval_seconds': 2, 'batch_size': 10, 'max_retry': 3},
            'admin_filters': {'request_statuses': [], 'work_order_statuses': []},
            'deployment': {'use_docker_compose': True, 'data_dir': '/tmp'},
            'observability': {'enable_request_log': True, 'enable_wecom_log': True, 'retain_notification_days': 30},
        }
    )


def test_serverchan_notification_logs_sent(monkeypatch):
    request = RepairRequest(
        id=1,
        request_no='REQ001',
        customer_name='测试客户',
        customer_phone='13800000000',
        vehicle_plate='粤B12345',
        location='A栋101',
        problem_type='空调故障',
        problem_desc='不制冷',
        attachments_json=[],
        status='PENDING_REVIEW',
    )
    session = DummySession()

    class DummyResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {'code': 0, 'message': 'success'}

    class DummyClient:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url: str, data: dict):
            assert url == 'https://sctapi.ftqq.com/sc-send-key.send'
            assert data['title'].startswith('[测试通知]')
            assert '立即处理' in data['desp']
            assert 'http://testserver/ops/?expected_role=dispatcher#reviews' in data['desp']
            return DummyResponse()

    monkeypatch.setattr('app.services.notifications.httpx.Client', lambda timeout=10.0: DummyClient())
    notifier = NotificationService(_build_settings('serverchan', send_key='sc-send-key'))
    result = notifier.send_review_reminder(session, request)

    assert result.status == 'SENT'
    assert len(session.items) == 1
    log = session.items[0]
    assert log.status == 'SENT'
    assert log.message_type == 'serverchan'


def test_serverchan_missing_send_key_returns_failed_log():
    request = RepairRequest(
        id=1,
        request_no='REQ001',
        customer_name='测试客户',
        customer_phone='13800000000',
        vehicle_plate='粤B12345',
        location='A栋101',
        problem_type='空调故障',
        problem_desc='不制冷',
        attachments_json=[],
        status='PENDING_REVIEW',
    )
    session = DummySession()
    notifier = NotificationService(_build_settings('serverchan'))

    result = notifier.send_review_reminder(session, request)

    assert result.status == 'FAILED'
    assert len(session.items) == 1
    assert session.items[0].status == 'FAILED'
