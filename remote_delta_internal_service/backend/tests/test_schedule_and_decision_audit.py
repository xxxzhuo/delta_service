from __future__ import annotations

import sys
import types
from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

if 'jdy_client' not in sys.modules:
    jdy_client = types.ModuleType('jdy_client')
    jdy_client.JdyClient = object
    jdy_client.JdyCredentials = object
    sys.modules['jdy_client'] = jdy_client
if 'app.services.delta_processor' not in sys.modules:
    delta_processor = types.ModuleType('app.services.delta_processor')

    class DeltaGenerationResult:
        pass

    delta_processor.DeltaGenerationResult = DeltaGenerationResult
    sys.modules['app.services.delta_processor'] = delta_processor
if 'app.services.jiandaoyun_completion' not in sys.modules:
    jiandaoyun_completion = types.ModuleType('app.services.jiandaoyun_completion')

    class JiandaoyunCompletedWorkOrderSyncService:
        def __init__(self, settings) -> None:
            self.settings = settings

        def sync_completed_work_order(self, session: Session, work_order) -> None:
            return None

    jiandaoyun_completion.JiandaoyunCompletedWorkOrderSyncService = JiandaoyunCompletedWorkOrderSyncService
    sys.modules['app.services.jiandaoyun_completion'] = jiandaoyun_completion
if 'app.services.notifications' not in sys.modules:
    notifications = types.ModuleType('app.services.notifications')

    class NotificationService:
        pass

    notifications.NotificationService = NotificationService
    sys.modules['app.services.notifications'] = notifications
if 'delta_customer_request.core.vehicle_plate' not in sys.modules:
    delta_pkg = types.ModuleType('delta_customer_request')
    delta_core = types.ModuleType('delta_customer_request.core')
    vehicle_plate = types.ModuleType('delta_customer_request.core.vehicle_plate')
    vehicle_plate.normalize_vehicle_plate = lambda value: (value or '').strip()
    sys.modules.setdefault('delta_customer_request', delta_pkg)
    sys.modules.setdefault('delta_customer_request.core', delta_core)
    sys.modules['delta_customer_request.core.vehicle_plate'] = vehicle_plate

from app.db.session import Base
from app.models.entities import AsyncJob, DecisionAuditRecord, RepairRequest, RequestPlan, ScheduleAssignment, WorkOrder, WorkOrderEvent
from app.schemas.api import RedispatchRequest, RepairRequestCreate, ReviewDecisionSubmit, ScheduleAdjustmentReview, ScheduleAdjustmentSubmit, WorkOrderCancelRequest, WorkOrderProgressUpdate
from app.services import request_flow
from app.services.request_flow import EngineerScheduleService, RequestService, ReviewService, ScheduleAdjustmentService, WorkerService, WorkOrderService, normalize_dispatch_schedule
from app.services.schedule_windows import SCHEDULE_WINDOWS, build_scheduled_at

MORNING, AFTERNOON, EVENING = SCHEDULE_WINDOWS


class FakeNotifier:
    def __init__(self) -> None:
        self.settings = SimpleNamespace(app=SimpleNamespace(timezone='Asia/Shanghai'))

    def send_work_order_dispatch(self, session: Session, work_order: WorkOrder, is_redispatch: bool = False):
        return None

    def send_work_order_cancelled(self, session: Session, work_order: WorkOrder):
        return None

    def send_schedule_changed(self, session: Session, work_order: WorkOrder, receiver_userids: list[str], reason: str = ''):
        return None

    def send_review_reminder(self, session: Session, repair_request: RepairRequest):
        return None

    def process_pending_notifications(self, session: Session, *, limit: int = 10, max_retry: int = 3):
        return 0


class RaisingGenerator:
    def generate(self, request_payload):
        raise RuntimeError('processor unavailable')


@pytest.fixture()
def session() -> Session:
    engine = create_engine('sqlite:///:memory:', future=True)
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with factory() as db:
        yield db


@pytest.fixture()
def internal_users(monkeypatch):
    users = {
        'lisi': SimpleNamespace(userid='lisi', name='Li Si', roles=['engineer'], has_role=lambda role: role == 'engineer'),
        'wangwu': SimpleNamespace(userid='wangwu', name='Wang Wu', roles=['engineer'], has_role=lambda role: role == 'engineer'),
    }

    def find_user(_settings, userid):
        return users.get(userid)

    def find_user_by_name(_settings, name, role=None):
        for user in users.values():
            if user.name == name and (role is None or user.has_role(role)):
                return user
        return None

    monkeypatch.setattr(request_flow, 'find_internal_user', find_user)
    monkeypatch.setattr(request_flow, 'find_internal_user_by_name', find_user_by_name)
    monkeypatch.setattr(
        request_flow,
        'public_internal_user_payload',
        lambda _settings: [{'userid': item.userid, 'name': item.name, 'roles': item.roles} for item in users.values()],
    )
    return users


def _pending_request(session: Session) -> RepairRequest:
    repair_request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status=request_flow.REQUEST_STATUS_PENDING_REVIEW,
    )
    session.add(repair_request)
    session.flush()
    session.add(
        RequestPlan(
            request_id=repair_request.id,
            plan_code='A',
            title='Plan A',
            summary='Recommended plan',
            content_json={
                'plan_code': 'A',
                'title': 'Plan A',
                'summary': 'Recommended plan',
                'engineer_name': 'Li Si',
                'engineer_wecom_userid': 'lisi',
                'scheduled_at': '2026-06-23 09:00:00',
                'task_content': 'Check wiring',
            },
        )
    )
    session.commit()
    return repair_request


def test_schedule_window_normalization_accepts_new_and_historical_values() -> None:
    assert normalize_dispatch_schedule(build_scheduled_at('2026-06-23', MORNING)) == build_scheduled_at('2026-06-23', MORNING)
    assert normalize_dispatch_schedule('2026-06-23 14:00-15:00') == build_scheduled_at('2026-06-23', AFTERNOON)
    assert normalize_dispatch_schedule('2026-06-23 19:00:00') == build_scheduled_at('2026-06-23', EVENING)
    with pytest.raises(HTTPException):
        normalize_dispatch_schedule('2026-06-23 noon')


def test_business_timestamps_use_beijing_time(session: Session, monkeypatch) -> None:
    fixed_now = datetime(2026, 6, 23, 9, 8, 7)
    monkeypatch.setattr(request_flow, 'beijing_compact_now', lambda: '20260623090807')
    monkeypatch.setattr('app.models.entities.beijing_now', lambda: fixed_now)

    result = RequestService().create_request(
        session,
        RepairRequestCreate(
            customer_name='Customer A',
            customer_phone='13800000000',
            location='Site A',
            problem_type='Electrical',
            problem_desc='Cannot start',
        ),
    )

    repair_request = session.get(RepairRequest, result['request_id'])
    assert result['request_no'].startswith('REQ20260623090807')
    assert repair_request.created_at == fixed_now


def test_worker_skips_future_scheduled_jobs(session: Session, monkeypatch) -> None:
    now = datetime(2026, 6, 23, 9, 0, 0)
    monkeypatch.setattr(request_flow, 'beijing_now', lambda: now)
    repair_request = RepairRequest(
        request_no='REQFUTURE',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status=request_flow.REQUEST_STATUS_SUBMITTED,
    )
    session.add(repair_request)
    session.flush()
    job = AsyncJob(
        job_type=request_flow.JOB_TYPE_GENERATE_PLANS,
        biz_id=repair_request.id,
        status=request_flow.JOB_PENDING,
        scheduled_at=now + request_flow.timedelta(minutes=5),
    )
    session.add(job)
    session.commit()

    processed = WorkerService(RaisingGenerator(), FakeNotifier()).process_pending_jobs(session, limit=10)

    session.refresh(job)
    assert processed == 0
    assert job.status == request_flow.JOB_PENDING
    assert job.retry_count == 0


def test_worker_reschedules_failed_jobs_with_backoff(session: Session, monkeypatch) -> None:
    now = datetime(2026, 6, 23, 9, 0, 0)
    monkeypatch.setattr(request_flow, 'beijing_now', lambda: now)
    repair_request = RepairRequest(
        request_no='REQRETRY',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status=request_flow.REQUEST_STATUS_SUBMITTED,
    )
    session.add(repair_request)
    session.flush()
    job = AsyncJob(
        job_type=request_flow.JOB_TYPE_GENERATE_PLANS,
        biz_id=repair_request.id,
        status=request_flow.JOB_PENDING,
        scheduled_at=now,
    )
    session.add(job)
    session.commit()

    processed = WorkerService(RaisingGenerator(), FakeNotifier(), max_retry=3).process_pending_jobs(session, limit=10)

    session.refresh(job)
    session.refresh(repair_request)
    assert processed == 1
    assert job.status == request_flow.JOB_PENDING
    assert job.retry_count == 1
    assert job.scheduled_at == now + request_flow.timedelta(seconds=60)
    assert repair_request.status == request_flow.REQUEST_STATUS_PROCESSING


def test_serializes_legacy_utc_timestamp_as_beijing_time() -> None:
    assert request_flow._serialize_dt(datetime(2026, 6, 22, 1, 8, 7)) == '2026-06-22T09:08:07'
    assert request_flow._serialize_dt(datetime(2026, 6, 23, 9, 8, 7)) == '2026-06-23T09:08:07'


def test_default_schedule_week_uses_beijing_today(session: Session, monkeypatch, internal_users) -> None:
    monkeypatch.setattr(request_flow, 'beijing_today', lambda: datetime(2026, 6, 21).date())

    payload = EngineerScheduleService(SimpleNamespace()).schedule(session)

    assert payload['date_from'] == '2026-06-15'
    assert payload['date_to'] == '2026-06-21'


def test_schedule_splits_junior_engineers_out_of_matrix(session: Session, monkeypatch) -> None:
    monkeypatch.setattr(
        request_flow,
        'public_internal_user_payload',
        lambda _settings: [
            {'userid': 'senior-a', 'name': 'Senior A', 'roles': ['engineer']},
            {'userid': 'junior-a', 'name': 'Junior A', 'roles': ['engineer']},
        ],
    )
    monkeypatch.setattr(request_flow, 'backfill_engineer_assignments', lambda _session, _settings: False)
    snapshot = SimpleNamespace(
        senior_skills={'Senior A': {}},
        staff_schedule={'Senior A': {}},
        engineer_userids={'Senior A': 'senior-a', 'Junior A': 'junior-a'},
        customers={'Mine A': {'junior_maintenance': 'Junior A'}},
    )
    monkeypatch.setattr(EngineerScheduleService, '_current_reference_snapshot', lambda _self: snapshot)
    repair_request = RepairRequest(
        request_no='REQSCHEDULE',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Mine A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status=request_flow.REQUEST_STATUS_COMPLETED,
    )
    session.add(repair_request)
    session.flush()
    senior_order = WorkOrder(
        work_order_no='WO-SENIOR',
        request_id=repair_request.id,
        status=request_flow.WORK_ORDER_DISPATCHED,
        engineer_name='Senior A',
        engineer_wecom_userid='senior-a',
        scheduled_at=build_scheduled_at('2026-06-23', MORNING),
        task_content='Task',
        final_plan_snapshot_json={},
    )
    junior_order = WorkOrder(
        work_order_no='WO-JUNIOR',
        request_id=repair_request.id,
        status=request_flow.WORK_ORDER_DISPATCHED,
        engineer_name='Junior A',
        engineer_wecom_userid='junior-a',
        scheduled_at=build_scheduled_at('2026-06-23', MORNING),
        task_content='Task',
        final_plan_snapshot_json={},
    )
    session.add_all([senior_order, junior_order])
    session.flush()
    session.add_all(
        [
            ScheduleAssignment(
                work_order_id=senior_order.id,
                engineer_userid='senior-a',
                engineer_name='Senior A',
                scheduled_date='2026-06-23',
                schedule_window=MORNING,
                status=request_flow.WORK_ORDER_DISPATCHED,
            ),
            ScheduleAssignment(
                work_order_id=junior_order.id,
                engineer_userid='junior-a',
                engineer_name='Junior A',
                scheduled_date='2026-06-23',
                schedule_window=MORNING,
                status=request_flow.WORK_ORDER_DISPATCHED,
            ),
        ]
    )
    session.commit()

    payload = EngineerScheduleService(SimpleNamespace()).schedule(session, date_from='2026-06-23', date_to='2026-06-23')

    assert [item['userid'] for item in payload['engineers']] == ['senior-a']
    assert [item['userid'] for item in payload['junior_engineers']] == ['junior-a']
    assert 'junior-a' not in payload['cells']
    assert payload['cells']['senior-a']['2026-06-23'][MORNING]['count'] == 1
    assert payload['cells']['senior-a']['2026-06-23'][MORNING]['work_orders'][0]['work_order_no'] == 'WO-SENIOR'


def test_review_decision_writes_audit_record_and_schedule_assignment(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)

    result = ReviewService(FakeNotifier()).submit_decision(
        session,
        repair_request.id,
        ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
    )

    work_order = session.get(WorkOrder, result['work_order_id'])
    audit = session.scalars(select(DecisionAuditRecord)).one()
    assignment = session.scalars(select(ScheduleAssignment).where(ScheduleAssignment.work_order_id == work_order.id)).one()
    assert work_order.scheduled_at == build_scheduled_at('2026-06-23', MORNING)
    assert audit.ai_original_plan_json['scheduled_at'] == '2026-06-23 09:00:00'
    assert audit.human_final_plan_json['scheduled_at'] == build_scheduled_at('2026-06-23', MORNING)
    assert assignment.engineer_userid == 'lisi'
    assert assignment.scheduled_date == '2026-06-23'


def test_review_decision_rejects_plan_without_engineer_userid(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)
    plan = session.scalars(select(RequestPlan).where(RequestPlan.request_id == repair_request.id)).one()
    plan.content_json = {
        **plan.content_json,
        'engineer_name': 'Unknown Engineer',
        'engineer_wecom_userid': '',
    }
    session.commit()

    with pytest.raises(HTTPException) as exc_info:
        ReviewService(FakeNotifier()).submit_decision(
            session,
            repair_request.id,
            ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
        )

    assert exc_info.value.status_code == 400
    assert 'userid' in exc_info.value.detail


def test_redispatch_rejects_invalid_schedule_window(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)
    result = ReviewService(FakeNotifier()).submit_decision(
        session,
        repair_request.id,
        ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
    )

    with pytest.raises(HTTPException):
        WorkOrderService(FakeNotifier()).redispatch(
            session,
            result['work_order_id'],
            RedispatchRequest(engineer_name='Li Si', engineer_wecom_userid='lisi', scheduled_at='2026-06-25 noon'),
            operator_name='Admin User',
        )


def test_redispatch_rejects_empty_engineer_userid(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)
    result = ReviewService(FakeNotifier()).submit_decision(
        session,
        repair_request.id,
        ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
    )

    with pytest.raises(HTTPException) as exc_info:
        WorkOrderService(FakeNotifier()).redispatch(
            session,
            result['work_order_id'],
            RedispatchRequest(engineer_name='Unknown Engineer', engineer_wecom_userid='', scheduled_at=build_scheduled_at('2026-06-25', MORNING)),
            operator_name='Admin User',
        )

    assert exc_info.value.status_code == 400
    assert 'userid' in exc_info.value.detail


def test_work_order_progress_rejects_repeated_status(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)
    result = ReviewService(FakeNotifier()).submit_decision(
        session,
        repair_request.id,
        ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
    )
    service = WorkOrderService(FakeNotifier())
    service.update_progress_for_engineer(
        session,
        result['work_order_id'],
        WorkOrderProgressUpdate(status=request_flow.WORK_ORDER_IN_PROGRESS, remark='Started'),
        engineer_userid='lisi',
        engineer_name='Li Si',
    )

    with pytest.raises(HTTPException) as exc_info:
        service.update_progress_for_engineer(
            session,
            result['work_order_id'],
            WorkOrderProgressUpdate(status=request_flow.WORK_ORDER_IN_PROGRESS, remark='Again'),
            engineer_userid='lisi',
            engineer_name='Li Si',
        )

    assert exc_info.value.status_code == 400
    assert '状态' in exc_info.value.detail


def test_done_work_order_is_terminal_for_cancel_and_redispatch(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)
    result = ReviewService(FakeNotifier()).submit_decision(
        session,
        repair_request.id,
        ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
    )
    service = WorkOrderService(FakeNotifier())
    service.update_progress_for_engineer(
        session,
        result['work_order_id'],
        WorkOrderProgressUpdate(status=request_flow.WORK_ORDER_DONE, remark='Done'),
        engineer_userid='lisi',
        engineer_name='Li Si',
    )

    with pytest.raises(HTTPException):
        service.cancel(
            session,
            result['work_order_id'],
            WorkOrderCancelRequest(remark='Too late'),
            operator_name='Admin User',
        )
    with pytest.raises(HTTPException):
        service.redispatch(
            session,
            result['work_order_id'],
            RedispatchRequest(engineer_name='Wang Wu', engineer_wecom_userid='wangwu', scheduled_at=build_scheduled_at('2026-06-25', MORNING)),
            operator_name='Admin User',
        )


def test_schedule_backfills_assignment_from_legacy_work_order(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)
    result = ReviewService(FakeNotifier()).submit_decision(
        session,
        repair_request.id,
        ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
    )
    session.query(ScheduleAssignment).delete()
    session.commit()

    EngineerScheduleService(SimpleNamespace()).schedule(session, date_from='2026-06-23', date_to='2026-06-23')

    assignment = session.scalars(select(ScheduleAssignment).where(ScheduleAssignment.work_order_id == result['work_order_id'])).one()
    assert assignment.engineer_userid == 'lisi'
    assert assignment.scheduled_date == '2026-06-23'


def test_admin_schedule_adjustment_updates_assignment_and_work_order_without_redispatch(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)
    result = ReviewService(FakeNotifier()).submit_decision(
        session,
        repair_request.id,
        ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
    )
    work_order = session.get(WorkOrder, result['work_order_id'])

    ScheduleAdjustmentService(FakeNotifier()).admin_adjust(
        session,
        ScheduleAdjustmentSubmit(
            work_order_id=work_order.id,
            target_engineer_name='Wang Wu',
            target_engineer_userid='wangwu',
            scheduled_date='2026-06-24',
            schedule_window=AFTERNOON,
            reason='Customer rescheduled',
        ),
        operator_name='Admin User',
    )

    session.refresh(work_order)
    assignment = session.scalars(select(ScheduleAssignment).where(ScheduleAssignment.work_order_id == work_order.id)).one()
    event = session.scalars(select(WorkOrderEvent).where(WorkOrderEvent.event_type == 'SCHEDULE_CHANGED')).one()
    assert work_order.engineer_wecom_userid == 'wangwu'
    assert work_order.scheduled_at == build_scheduled_at('2026-06-24', AFTERNOON)
    assert work_order.dispatch_count == 1
    assert assignment.engineer_userid == 'wangwu'
    assert event.before_json['engineer_userid'] == 'lisi'
    assert event.after_json['engineer_userid'] == 'wangwu'


def test_admin_approves_and_rejects_engineer_schedule_requests(session: Session, internal_users) -> None:
    repair_request = _pending_request(session)
    result = ReviewService(FakeNotifier()).submit_decision(
        session,
        repair_request.id,
        ReviewDecisionSubmit(decision_type='USE_A', reviewer_name='Admin User', reviewer_user_id='zhangjunbao'),
    )
    service = ScheduleAdjustmentService(FakeNotifier())
    request_payload = service.create_engineer_request(
        session,
        ScheduleAdjustmentSubmit(work_order_id=result['work_order_id'], scheduled_date='2026-06-24', schedule_window=AFTERNOON, reason='Schedule conflict'),
        engineer_userid='lisi',
        engineer_name='Li Si',
    )

    approved = service.approve(session, request_payload['id'], ScheduleAdjustmentReview(comment='Agree'), reviewer_name='Admin User')
    work_order = session.get(WorkOrder, result['work_order_id'])
    assert approved['status'] == request_flow.SCHEDULE_ADJUSTMENT_APPROVED
    assert work_order.scheduled_at == build_scheduled_at('2026-06-24', AFTERNOON)

    second = service.create_engineer_request(
        session,
        ScheduleAdjustmentSubmit(work_order_id=result['work_order_id'], scheduled_date='2026-06-25', schedule_window=EVENING, reason='Try again'),
        engineer_userid='lisi',
        engineer_name='Li Si',
    )
    rejected = service.reject(session, second['id'], ScheduleAdjustmentReview(comment='No'), reviewer_name='Admin User')
    assert rejected['status'] == request_flow.SCHEDULE_ADJUSTMENT_REJECTED
    assert session.get(WorkOrder, result['work_order_id']).scheduled_at == build_scheduled_at('2026-06-24', AFTERNOON)
