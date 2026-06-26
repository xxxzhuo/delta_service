"""Unit tests for the minimal Enterprise WeCom callback implementation."""

from __future__ import annotations

from app.core.config import MockPlan, Settings
from app.services.wecom_callback import WeComCallbackService


def _build_settings() -> Settings:
    return Settings.model_validate(
        {
            'app': {'name': 'repair-request-mvp'},
            'server': {
                'public_origin': 'http://testserver',
                'api_base_path': '/api',
                'ops_base_path': '/ops',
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
            'notifications': {'provider': 'wecom', 'button_text': '立即处理'},
            'wecom': {
                'corp_id': 'ww-test-corp',
                'agent_id': '1000002',
                'agent_secret': 'secret',
                'token': 'callback-token',
                'aes_key': 'abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG',
            },
            'serverchan': {'send_key': '', 'title_prefix': '[测试通知]'},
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


def test_verify_url_decrypts_plaintext():
    settings = _build_settings()
    service = WeComCallbackService(settings)
    timestamp = '1714900000'
    nonce = 'nonce-1'
    encrypted, signature = WeComCallbackService.encrypt_for_test(
        token=settings.wecom.token,
        aes_key=settings.wecom.aes_key,
        corp_id=settings.wecom.corp_id,
        plaintext='verification-ok',
        nonce=nonce,
        timestamp=timestamp,
    )

    assert service.verify_url(
        msg_signature=signature,
        timestamp=timestamp,
        nonce=nonce,
        echostr=encrypted,
    ) == 'verification-ok'


def test_handle_event_returns_success_dict():
    settings = _build_settings()
    service = WeComCallbackService(settings)
    timestamp = '1714900001'
    nonce = 'nonce-2'
    encrypted, signature = WeComCallbackService.encrypt_for_test(
        token=settings.wecom.token,
        aes_key=settings.wecom.aes_key,
        corp_id=settings.wecom.corp_id,
        plaintext='<xml><ToUserName><![CDATA[ww-test-corp]]></ToUserName><Event><![CDATA[change_contact]]></Event></xml>',
        nonce=nonce,
        timestamp=timestamp,
    )
    body = f'<xml><Encrypt><![CDATA[{encrypted}]]></Encrypt></xml>'.encode('utf-8')

    assert service.handle_event(
        msg_signature=signature,
        timestamp=timestamp,
        nonce=nonce,
        body=body,
    ) == {'result': 'success'}
