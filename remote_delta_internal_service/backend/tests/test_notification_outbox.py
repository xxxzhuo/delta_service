from __future__ import annotations

import sys
import types
from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker


if 'wecom_notify' not in sys.modules:
    wecom_notify = types.ModuleType('wecom_notify')
    targets = types.ModuleType('wecom_notify.targets')

    class _Target:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

    class NotifyProfile:
        def __init__(self, targets=None) -> None:
            self.targets = targets or []

    class TextCardMessage:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

    class WeComCredentials:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

    class WeComNotifyClient:
        def __init__(self, credentials) -> None:
            self.credentials = credentials

        def send(self, profile, message):
            return []

    wecom_notify.NotifyProfile = NotifyProfile
    wecom_notify.TextCardMessage = TextCardMessage
    wecom_notify.WeComCredentials = WeComCredentials
    wecom_notify.WeComNotifyClient = WeComNotifyClient
    wecom_notify.AppChatTarget = _Target
    wecom_notify.PartyTarget = _Target
    wecom_notify.TagTarget = _Target
    wecom_notify.UserTarget = _Target
    wecom_notify.WebhookTarget = _Target
    targets.NotifyTarget = _Target
    sys.modules['wecom_notify'] = wecom_notify
    sys.modules['wecom_notify.targets'] = targets

sys.modules.pop('app.services.notifications', None)

from app.core.env_overrides import ConfigSecretError, validate_required_secrets
from app.db.session import Base
from app.models.entities import NotificationLog, NotificationOutbox, RepairRequest, WorkOrder
from app.services.notifications import NotificationResult, NotificationService


def _settings(provider: str = 'mock', work_order_provider: str = '') -> SimpleNamespace:
    return SimpleNamespace(
        notifications=SimpleNamespace(provider=provider, work_order_provider=work_order_provider, button_text='View'),
        server=SimpleNamespace(admin_base_url='https://example.test/admin', engineer_base_url='https://example.test/engineer', review_page_hash='reviews'),
        serverchan=SimpleNamespace(send_key='', title_prefix='', channel='', openid=''),
        wecom=SimpleNamespace(
            review_card_title='Review request',
            review_reminder_targets=[],
            review_receivers=['dispatch_admin'],
            work_order_targets=[],
            default_work_order_receivers=[],
            redispatch_card_title='Redispatch',
            work_order_card_title='Dispatch',
            cancel_card_title='Cancel',
            corp_id='corp',
            agent_id='agent',
            agent_secret='secret',
        ),
    )


def _session() -> Session:
    engine = create_engine('sqlite:///:memory:', future=True)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)()


def test_notification_send_enqueues_and_worker_delivers_mock_notification() -> None:
    session = _session()
    request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status='PENDING_REVIEW',
    )
    session.add(request)
    session.commit()

    service = NotificationService(_settings())
    result = service.send_review_reminder(session, request)
    session.commit()

    assert result.status == 'QUEUED'
    outbox = session.scalars(select(NotificationOutbox)).one()
    assert outbox.status == 'PENDING'
    assert session.scalars(select(NotificationLog)).all() == []

    processed = service.process_pending_notifications(session, limit=5, max_retry=3)

    session.refresh(outbox)
    log = session.scalars(select(NotificationLog)).one()
    assert processed == 1
    assert outbox.status == 'SENT'
    assert outbox.retry_count == 0
    assert outbox.last_error == ''
    assert log.status == 'MOCKED'
    assert log.biz_type == 'REVIEW_REMINDER'


def test_notification_worker_retries_and_records_failure_reason() -> None:
    session = _session()
    request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status='PENDING_REVIEW',
    )
    session.add(request)
    session.commit()

    service = NotificationService(_settings(provider='missing'))
    service.send_review_reminder(session, request)
    session.commit()

    processed = service.process_pending_notifications(session, limit=5, max_retry=3)

    outbox = session.scalars(select(NotificationOutbox)).one()
    log = session.scalars(select(NotificationLog)).one()
    assert processed == 1
    assert outbox.status == 'PENDING'
    assert outbox.retry_count == 1
    assert 'unsupported provider' in outbox.last_error
    assert log.status == 'FAILED'


def test_notification_failure_summary_keeps_http_status_and_response_body() -> None:
    summary = NotificationService._format_failure(
        {
            'error': 'Client error',
            'status_code': 400,
            'response_body': '{"code":40001,"message":"bad send key"}',
        }
    )

    assert 'Client error' in summary
    assert 'status_code=400' in summary
    assert 'bad send key' in summary


def test_notification_daily_quota_defers_until_next_day_without_burning_retry() -> None:
    session = _session()
    request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status='PENDING_REVIEW',
    )
    session.add(request)
    session.commit()

    class QuotaLimitedService(NotificationService):
        def _deliver_and_log(self, *args, **kwargs):
            return NotificationResult(
                status='FAILED',
                response_payload={
                    'error': 'Client error',
                    'status_code': 400,
                    'response_body': '{"code":40001,"scode":471,"message":"daily limit exceeded"}',
                },
            )

    service = QuotaLimitedService(_settings(provider='wecom'))
    service.send_review_reminder(session, request)
    session.commit()
    outbox = session.scalars(select(NotificationOutbox)).one()
    outbox.retry_count = 2
    session.commit()

    processed = service.process_pending_notifications(session, limit=5, max_retry=3)

    session.refresh(outbox)
    assert processed == 1
    assert outbox.status == 'PENDING'
    assert outbox.retry_count == 2
    assert outbox.next_attempt_at.hour == 0
    assert outbox.next_attempt_at.minute == 10
    assert 'status_code=400' in outbox.last_error
    assert 'scode' in outbox.last_error


def test_review_and_work_order_dispatch_use_wecom_provider() -> None:
    session = _session()
    request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status='PENDING_REVIEW',
    )
    session.add(request)
    session.flush()
    work_order = WorkOrder(
        work_order_no='WOTEST',
        request_id=request.id,
        status='DISPATCHED',
        engineer_name='Engineer A',
        engineer_wecom_userid='engineer-a',
        scheduled_at='2026-06-24 morning',
        task_content='Inspect vehicle',
        final_plan_snapshot_json={},
    )
    session.add(work_order)
    session.commit()
    calls: list[str] = []

    class RoutedService(NotificationService):
        def _send_wecom(self, *args, **kwargs):
            calls.append('wecom')
            return NotificationResult(status='SENT', response_payload={'provider': 'wecom'})

    service = RoutedService(_settings(provider='wecom', work_order_provider='wecom'))
    service.send_review_reminder(session, request)
    service.send_work_order_dispatch(session, work_order)
    session.commit()

    processed = service.process_pending_notifications(session, limit=5, max_retry=3)

    assert processed == 2
    assert calls == ['wecom', 'wecom']


def test_work_order_dispatch_allows_phone_like_wecom_userid_from_contacts() -> None:
    session = _session()
    request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status='PENDING_REVIEW',
    )
    session.add(request)
    session.flush()
    work_order = WorkOrder(
        work_order_no='WOTEST',
        request_id=request.id,
        status='DISPATCHED',
        engineer_name='Engineer A',
        engineer_wecom_userid='13723418463',
        scheduled_at='2026-06-24 morning',
        task_content='Inspect vehicle',
        final_plan_snapshot_json={},
    )
    session.add(work_order)
    session.commit()
    calls: list[str] = []

    class RoutedService(NotificationService):
        def _send_wecom(self, *args, **kwargs):
            calls.append('wecom')
            return NotificationResult(status='SENT', response_payload={'provider': 'wecom'})

    service = RoutedService(_settings(provider='wecom', work_order_provider='wecom'))
    service.send_work_order_dispatch(session, work_order)
    session.commit()

    processed = service.process_pending_notifications(session, limit=5, max_retry=3)

    assert processed == 1
    assert calls == ['wecom']


def test_work_order_dispatch_falls_back_for_placeholder_userid() -> None:
    session = _session()
    request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status='PENDING_REVIEW',
    )
    session.add(request)
    session.flush()
    work_order = WorkOrder(
        work_order_no='WOTEST',
        request_id=request.id,
        status='DISPATCHED',
        engineer_name='Engineer A',
        engineer_wecom_userid='#admin',
        scheduled_at='2026-06-24 morning',
        task_content='Inspect vehicle',
        final_plan_snapshot_json={},
    )
    session.add(work_order)
    session.commit()
    calls: list[str] = []

    class RoutedService(NotificationService):
        def _send_wecom(self, *args, **kwargs):
            calls.append('wecom')
            return NotificationResult(status='SENT', response_payload={'provider': 'wecom'})

    service = RoutedService(_settings(provider='wecom', work_order_provider='wecom'))
    service.send_work_order_dispatch(session, work_order)
    session.commit()

    processed = service.process_pending_notifications(session, limit=5, max_retry=3)

    assert processed == 1
    assert calls == ['wecom']


def test_work_order_wecom_provider_requires_wecom_credentials() -> None:
    raw = {
        'security': {'jwt_secret': 'jwt', 'internal_users': []},
        'wechat_miniprogram': {'app_id': 'wx', 'app_secret': 'secret'},
        'notifications': {'provider': 'wecom', 'work_order_provider': 'wecom'},
        'wecom': {'corp_id': '', 'agent_id': '1000054', 'agent_secret': 'secret'},
    }

    try:
        validate_required_secrets(raw)
    except ConfigSecretError as exc:
        assert 'REPAIR_WECOM_CORP_ID' in str(exc)
    else:  # pragma: no cover - assertion clarity
        raise AssertionError('expected missing WeCom corp id to fail validation')
