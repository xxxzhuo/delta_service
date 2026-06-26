"""Unit tests for review decision edge cases."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.core.config import MockPlan, Settings
from app.services.notifications import NotificationService
from app.services.request_flow import ReviewService


class DummySection:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


def build_settings() -> Settings:
    return Settings.model_validate(
        {
            'app': {'name': 'repair-request-mvp'},
            'server': {
                'public_origin': 'http://testserver',
                'api_base_path': '/api',
                'ops_base_path': '/ops',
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
                    {'userid': 'admin', 'name': '管理员', 'role': 'admin', 'password': 'password'},
                    {'userid': 'dispatch_admin', 'name': '调度员', 'role': 'dispatcher', 'password': 'dispatch'},
                    {'userid': 'zhanggong', 'name': '张工', 'role': 'engineer', 'password': 'engineer'},
                ],
            },
            'wechat_miniprogram': {'app_id': 'x', 'app_secret': 'y'},
                'wecom': {},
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


def test_custom_plan_keeps_base_fields_when_blank_override():
    service = ReviewService(NotificationService(build_settings()))
    plan_map = {
        'A': {
            'plan_code': 'A',
            'title': '方案A',
            'summary': '摘要',
            'engineer_name': '张工',
            'engineer_wecom_userid': 'zhanggong',
            'scheduled_at': '2026-05-04 09:00:00',
            'task_content': '检查设备',
        }
    }

    from app.schemas.api import ReviewDecisionSubmit

    payload = ReviewDecisionSubmit(
        decision_type='CUSTOM',
        base_plan_code='A',
        reviewer_name='调度员',
        final_plan={
            'title': '方案A-人工调整版',
            'engineer_name': '',
            'scheduled_at': '',
            'task_content': '重点检查压缩机',
        },
    )

    final_plan = service._build_final_plan(plan_map, payload)
    assert final_plan['title'] == '方案A-人工调整版'
    assert final_plan['engineer_name'] == '张工'
    assert final_plan['scheduled_at'] == '2026-05-04 09:00:00'
    assert final_plan['task_content'] == '重点检查压缩机'


def test_custom_plan_fills_engineer_userid_from_config_name():
    """Resolve engineer display names back to configured userid values."""

    service = ReviewService(NotificationService(build_settings()))
    plan_map = {
        'A': {
            'plan_code': 'A',
            'title': '方案A',
            'summary': '摘要',
            'engineer_name': '张工',
            'engineer_wecom_userid': '',
            'scheduled_at': '2026-05-04 09:00:00',
            'task_content': '检查设备',
        }
    }

    from app.schemas.api import ReviewDecisionSubmit

    payload = ReviewDecisionSubmit(
        decision_type='CUSTOM',
        base_plan_code='A',
        reviewer_name='调度员',
        final_plan={
            'engineer_name': '张工',
            'scheduled_at': '2026-05-04 10:00:00',
            'task_content': '更换风机电容',
        },
    )

    final_plan = service._build_final_plan(plan_map, payload)
    assert final_plan['engineer_name'] == '张工'
    assert final_plan['engineer_wecom_userid'] == 'zhanggong'


def test_custom_plan_prefers_configured_engineer_userid_when_name_mismatches():
    """Treat configured userid as canonical when UI-submitted names disagree."""

    service = ReviewService(NotificationService(build_settings()))
    plan_map = {
        'A': {
            'plan_code': 'A',
            'title': '方案A',
            'summary': '摘要',
            'engineer_name': '张工',
            'engineer_wecom_userid': 'zhanggong',
            'scheduled_at': '2026-05-04 09:00:00',
            'task_content': '检查设备',
        }
    }

    from app.schemas.api import ReviewDecisionSubmit

    payload = ReviewDecisionSubmit(
        decision_type='CUSTOM',
        base_plan_code='A',
        reviewer_name='调度员',
        final_plan={
            'engineer_name': '错误姓名',
            'engineer_wecom_userid': 'zhanggong',
            'scheduled_at': '2026-05-04 11:00:00',
            'task_content': '复查线路',
        },
    )

    final_plan = service._build_final_plan(plan_map, payload)
    assert final_plan['engineer_name'] == '张工'
    assert final_plan['engineer_wecom_userid'] == 'zhanggong'


def test_direct_review_rejects_plan_without_engineer_userid():
    """Prevent work orders that no engineer account can see."""

    service = ReviewService(NotificationService(build_settings()))
    plan_map = {
        'A': {
            'plan_code': 'A',
            'title': '方案A',
            'summary': '摘要',
            'engineer_name': '待分配',
            'engineer_wecom_userid': '',
            'scheduled_at': '2026-05-04 09:00:00',
            'task_content': '检查设备',
        }
    }

    from app.schemas.api import ReviewDecisionSubmit

    payload = ReviewDecisionSubmit(
        decision_type='USE_A',
        reviewer_name='调度员',
    )

    with pytest.raises(HTTPException) as exc_info:
        service._build_final_plan(plan_map, payload)

    assert exc_info.value.status_code == 400
    assert 'engineer_wecom_userid' in str(exc_info.value.detail)
