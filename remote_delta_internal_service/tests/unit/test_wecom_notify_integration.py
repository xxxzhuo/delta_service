"""Tests for NotificationService + wecom_notify integration."""

from __future__ import annotations

from app.core.config import MockPlan, Settings
from app.models.entities import RepairRequest, WorkOrder
from app.services.notifications import NotificationService
from wecom_notify import SendResult


class DummySession:
    def __init__(self) -> None:
        self.items: list[object] = []

    def add(self, item: object) -> None:
        self.items.append(item)


def _build_wecom_settings() -> Settings:
    return Settings.model_validate(
        {
            'app': {'name': 'repair-request-mvp'},
            'server': {
                'public_origin': 'http://testserver',
                'api_base_path': '/api',
                'ops_base_path': '/ops',
                'admin_base_path': '/admin',
                'engineer_base_path': '/engineer',
                'customer_base_path': '/customer',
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
                    {'userid': 'SanFeng', 'name': '调度', 'role': 'dispatcher', 'password': 'x'},
                ],
            },
            'wechat_miniprogram': {'app_id': 'x', 'app_secret': 'y'},
            'notifications': {'provider': 'wecom', 'button_text': '查看'},
            'wecom': {
                'corp_id': 'corp',
                'agent_id': '1001',
                'agent_secret': 'sec',
                'review_receivers': ['SanFeng'],
            },
            'serverchan': {'send_key': ''},
            'mock_processor': {
                'enabled': True,
                'plans': [
                    MockPlan(
                        plan_code='A',
                        title='方案A',
                        summary='摘要',
                        engineer_name='张工',
                        engineer_wecom_userid='eng_li',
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


def test_wecom_provider_delegates_to_wecom_notify(monkeypatch) -> None:
    sent: list[dict] = []

    class FakeClient:
        def send(self, profile, message):
            sent.append({'targets': len(profile.targets), 'title': message.title})
            return [
                SendResult(
                    status='SENT',
                    target_kind='user',
                    target_label='touser=SanFeng',
                    message_type='textcard',
                    request_payload={},
                    response_payload={'errcode': 0},
                )
            ]

    monkeypatch.setattr(
        'app.services.notifications.WeComNotifyClient',
        lambda credentials: FakeClient(),
    )
    session = DummySession()
    request = RepairRequest(
        id=1,
        request_no='REQ001',
        customer_name='客户',
        customer_phone='13800000000',
        vehicle_plate='',
        location='A栋',
        problem_type='故障',
        problem_desc='描述',
        attachments_json=[],
        status='PENDING_REVIEW',
    )
    notifier = NotificationService(_build_wecom_settings())
    result = notifier.send_review_reminder(session, request)

    assert result.status == 'SENT'
    assert sent[0]['targets'] == 1
    assert len(session.items) == 1
    assert session.items[0].message_type == 'textcard'
