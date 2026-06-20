"""Core business services for request processing, review, and work orders.

The MVP has a short workflow, but the services are already separated by intent:
request creation schedules background work, the worker generates plans, and human
review finalizes the request into a work order. This separation is the main seam
that keeps future complexity from leaking across the whole codebase.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.models.entities import AsyncJob, RepairRequest, RequestPlan, RequestProcessingResult, ReviewDecision, WorkOrder, WorkOrderEvent
from app.schemas.api import RepairRequestCreate, RepairRequestSummary, RedispatchRequest, ReviewDecisionSubmit, WorkOrderCancelRequest, WorkOrderProgressUpdate
from app.services.delta_processor import DeltaGenerationResult
from app.services.notifications import NotificationService
from app.services.plans import MockPlanGenerator
from app.services.processing_views import build_customer_progress, build_processing_view
from delta_customer_request.core.vehicle_plate import normalize_vehicle_plate

REQUEST_STATUS_SUBMITTED = 'SUBMITTED'
REQUEST_STATUS_PROCESSING = 'PROCESSING'
REQUEST_STATUS_PENDING_REVIEW = 'PENDING_REVIEW'
REQUEST_STATUS_WAITING_SPARE = 'WAITING_SPARE'
REQUEST_STATUS_COMPLETED = 'COMPLETED'
REQUEST_STATUS_FAILED = 'FAILED'

WORK_ORDER_CREATED = 'CREATED'
WORK_ORDER_DISPATCHED = 'DISPATCHED'
WORK_ORDER_IN_PROGRESS = 'IN_PROGRESS'
WORK_ORDER_DONE = 'DONE'
WORK_ORDER_CANCELLED = 'CANCELLED'

# Work orders that have left the pre-dispatch ``CREATED`` state count toward the
# dashboard's cumulative "dispatched" metric even after engineers advance them.
WORK_ORDER_DISPATCHED_PIPELINE_STATUSES = (
    WORK_ORDER_DISPATCHED,
    WORK_ORDER_IN_PROGRESS,
    WORK_ORDER_DONE,
    WORK_ORDER_CANCELLED,
)

JOB_PENDING = 'PENDING'
JOB_RUNNING = 'RUNNING'
JOB_DONE = 'DONE'
JOB_FAILED = 'FAILED'
JOB_TYPE_GENERATE_PLANS = 'GENERATE_PLANS'
JOB_TYPE_REPROCESS_WAITING_SPARE = 'REPROCESS_WAITING_SPARE'
PROCESSOR_JOB_TYPES = (JOB_TYPE_GENERATE_PLANS, JOB_TYPE_REPROCESS_WAITING_SPARE)


def _now_compact() -> str:
    return datetime.utcnow().strftime('%Y%m%d%H%M%S')


def _serialize_dt(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _normalize_internal_engineer_assignment(settings, engineer_name: str, engineer_wecom_userid: str) -> tuple[str, str]:
    """Normalize engineer display name and userid against configured accounts.

    Operators often think in terms of a person's display name while access
    control later relies on the persisted `userid`. To prevent "the card says
    张工 but the engineer portal cannot see the order" mismatches, this helper
    reconciles the two values against `security.internal_users`.
    """

    normalized_name = (engineer_name or '').strip()
    normalized_userid = (engineer_wecom_userid or '').strip()
    if not settings:
        return normalized_name, normalized_userid

    matched_person = None
    if normalized_userid:
        matched_person = settings.security.find_person(normalized_userid)
        if matched_person and matched_person.has_role('engineer'):
            return matched_person.name, matched_person.userid

    matched_by_name = settings.security.find_user_by_name(normalized_name, role='engineer')
    if matched_by_name:
        return matched_by_name.name, matched_by_name.userid
    return normalized_name, normalized_userid


def _request_to_summary(item: RepairRequest) -> RepairRequestSummary:
    return RepairRequestSummary(
        id=item.id,
        request_no=item.request_no,
        customer_name=item.customer_name,
        customer_phone=item.customer_phone,
        vehicle_plate=item.vehicle_plate or '',
        location=item.location,
        problem_type=item.problem_type,
        problem_desc=item.problem_desc,
        service_suspension=bool(item.service_suspension),
        status=item.status,
        selected_plan_code=item.selected_plan_code,
        created_at=_serialize_dt(item.created_at) or '',
        updated_at=_serialize_dt(item.updated_at) or '',
    )


class RequestService:
    """Create and query repair requests.

    The service owns the hand-off between the HTTP request lifecycle and the
    asynchronous processor by creating a corresponding async job for every new
    repair request.
    """

    def create_request(self, session: Session, payload: RepairRequestCreate) -> dict[str, Any]:
        """Persist one customer request and enqueue plan generation.

        The payload is stored almost verbatim so later customer-facing fields
        such as `vehicle_plate` can be added to the MVP without introducing a
        second translation layer before review and dispatch.
        """

        request_no = f'REQ{_now_compact()}{uuid.uuid4().hex[:4].upper()}'
        repair_request = RepairRequest(
            request_no=request_no,
            customer_name=payload.customer_name,
            customer_phone=payload.customer_phone,
            vehicle_plate=normalize_vehicle_plate(payload.vehicle_plate),
            location=payload.location,
            problem_type=payload.problem_type,
            problem_desc=payload.problem_desc,
            service_suspension=1 if payload.service_suspension else 0,
            attachments_json=payload.attachments,
            wechat_openid=payload.wechat_openid,
            status=REQUEST_STATUS_SUBMITTED,
        )
        session.add(repair_request)
        session.flush()

        job = AsyncJob(
            job_type=JOB_TYPE_GENERATE_PLANS,
            biz_id=repair_request.id,
            status=JOB_PENDING,
        )
        session.add(job)
        session.commit()
        session.refresh(repair_request)
        return {
            'request_id': repair_request.id,
            'request_no': repair_request.request_no,
            'status': repair_request.status,
        }

    def list_requests(self, session: Session, status_filter: str | None = None, phone: str | None = None) -> list[dict[str, Any]]:
        query = select(RepairRequest).order_by(RepairRequest.created_at.desc())
        if status_filter:
            query = query.where(RepairRequest.status == status_filter)
        if phone:
            query = query.where(RepairRequest.customer_phone == phone)
        return [_request_to_summary(item).model_dump() for item in session.scalars(query).all()]

    def get_request_detail(self, session: Session, request_id: int) -> dict[str, Any]:
        """Return one request plus its plans, decisions, and work orders.

        The same detail payload is shared by the admin web portal and the mini
        program detail pages so all clients stay aligned on field names and
        workflow semantics.
        """

        repair_request = session.get(RepairRequest, request_id)
        if not repair_request:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='请求不存在')

        plans = session.scalars(select(RequestPlan).where(RequestPlan.request_id == request_id).order_by(RequestPlan.plan_code.asc())).all()
        decisions = session.scalars(select(ReviewDecision).where(ReviewDecision.request_id == request_id).order_by(ReviewDecision.created_at.desc())).all()
        work_orders = session.scalars(select(WorkOrder).where(WorkOrder.request_id == request_id).order_by(WorkOrder.created_at.desc())).all()
        processing_result = session.scalars(
            select(RequestProcessingResult)
            .where(RequestProcessingResult.request_id == request_id)
            .order_by(RequestProcessingResult.created_at.desc())
        ).first()
        processing_history = session.scalars(
            select(RequestProcessingResult)
            .where(RequestProcessingResult.request_id == request_id)
            .order_by(RequestProcessingResult.created_at.desc())
        ).all()
        processing_result_payload = {
            'id': processing_result.id,
            'processor_name': processing_result.processor_name,
            'processor_status': processing_result.processor_status,
            'trace_id': processing_result.trace_id,
            'data_snapshot_id': processing_result.data_snapshot_id,
            'result': processing_result.result_json,
            'analysis': processing_result.analysis_json,
            'order': processing_result.order_json,
            'human_fallback': processing_result.human_fallback_json,
            'waiting_spare': processing_result.waiting_spare_json,
            'errors': processing_result.errors_json or [],
            'created_at': _serialize_dt(processing_result.created_at),
        } if processing_result else None
        processing_view = build_processing_view(processing_result_payload)

        response_payload = {
            'request': _request_to_summary(repair_request).model_dump(),
            'attachments': repair_request.attachments_json or [],
            'plans': [
                {
                    'id': plan.id,
                    'plan_code': plan.plan_code,
                    'title': plan.title,
                    'summary': plan.summary,
                    'content': plan.content_json,
                    'created_at': _serialize_dt(plan.created_at),
                }
                for plan in plans
            ],
            'decisions': [
                {
                    'id': decision.id,
                    'decision_type': decision.decision_type,
                    'base_plan_code': decision.base_plan_code,
                    'final_plan': decision.final_plan_json,
                    'reviewer_name': decision.reviewer_name,
                    'comment': decision.comment,
                    'created_at': _serialize_dt(decision.created_at),
                }
                for decision in decisions
            ],
            'work_orders': [
                {
                    'id': work_order.id,
                    'work_order_no': work_order.work_order_no,
                    'status': work_order.status,
                    'engineer_name': work_order.engineer_name,
                    'scheduled_at': work_order.scheduled_at,
                    # Mini-program request pages need the latest work-order
                    # timestamp so the customer-facing "已完成" state can show a
                    # completion date without exposing the internal event list.
                    'updated_at': _serialize_dt(work_order.updated_at),
                    'task_content': work_order.task_content,
                }
                for work_order in work_orders
            ],
            'processing_result': processing_result_payload,
            'processing_history': [
                {
                    'id': item.id,
                    'processor_name': item.processor_name,
                    'processor_status': item.processor_status,
                    'trace_id': item.trace_id,
                    'data_snapshot_id': item.data_snapshot_id,
                    'created_at': _serialize_dt(item.created_at),
                }
                for item in processing_history
            ],
            'processing_view': processing_view,
        }
        response_payload['customer_progress'] = build_customer_progress(
            response_payload['request'],
            response_payload['work_orders'],
            processing_view,
        )
        return response_payload


class WorkerService:
    """Consume async jobs and generate plans.

    The worker is intentionally database-backed instead of queue-backed because
    the MVP only needs low concurrency. Each job writes intermediate state back
    to the database so manual review can happen later without keeping a worker
    process busy.
    """

    def __init__(self, generator: MockPlanGenerator, notifier: NotificationService, max_retry: int = 3) -> None:
        self.generator = generator
        self.notifier = notifier
        self.max_retry = max_retry

    def process_pending_jobs(self, session: Session, limit: int = 10) -> int:
        jobs = session.scalars(
            select(AsyncJob)
            .where(AsyncJob.status == JOB_PENDING, AsyncJob.job_type.in_(PROCESSOR_JOB_TYPES))
            .order_by(AsyncJob.created_at.asc())
            .limit(limit)
        ).all()
        processed = 0
        for job in jobs:
            processed += 1
            self._process_single_job(session, job)
        return processed

    def _process_single_job(self, session: Session, job: AsyncJob) -> None:
        claimed = session.execute(
            update(AsyncJob)
            .where(AsyncJob.id == job.id, AsyncJob.status == JOB_PENDING)
            .values(status=JOB_RUNNING, error_message='')
        ).rowcount
        session.commit()
        if not claimed:
            return

        job = session.get(AsyncJob, job.id)
        if not job:
            return
        repair_request = session.get(RepairRequest, job.biz_id)
        if not repair_request:
            job.status = JOB_FAILED
            job.error_message = '请求不存在'
            session.commit()
            return
        if repair_request.status == REQUEST_STATUS_COMPLETED:
            job.status = JOB_DONE
            job.error_message = ''
            session.commit()
            return

        request_payload = {
            'id': repair_request.id,
            'request_no': repair_request.request_no,
            'customer_name': repair_request.customer_name,
            'customer_phone': repair_request.customer_phone,
            'vehicle_plate': repair_request.vehicle_plate,
            'location': repair_request.location,
            'problem_type': repair_request.problem_type,
            'problem_desc': repair_request.problem_desc,
            'service_suspension': bool(repair_request.service_suspension),
            'created_at': repair_request.created_at,
            'trace_id': f'job-{job.id}:{repair_request.request_no}',
        }

        try:
            repair_request.status = REQUEST_STATUS_PROCESSING
            session.commit()

            plans: list[dict[str, Any]] | DeltaGenerationResult = self.generator.generate(request_payload)

            repair_request = session.get(RepairRequest, job.biz_id)
            job = session.get(AsyncJob, job.id)
            if not repair_request or not job:
                session.rollback()
                return

            if isinstance(plans, DeltaGenerationResult):
                self._store_processing_result(session, repair_request, plans)
                if plans.status == 'waiting_spare' and not plans.plans:
                    session.execute(delete(RequestPlan).where(RequestPlan.request_id == repair_request.id))
                    repair_request.status = REQUEST_STATUS_WAITING_SPARE
                    job.status = JOB_DONE
                    job.error_message = ''
                    self.notifier.send_review_reminder(session, repair_request)
                    session.commit()
                    return
                # Some Delta failures are explicitly marked as requiring
                # human review (for example an unknown vehicle plate). Those
                # still get a manual placeholder plan and must enter the
                # dispatcher queue instead of being hidden as terminal
                # FAILED requests.
                if plans.status == 'failed' and not plans.plans:
                    raise RuntimeError(self._format_processor_error(plans))
                plans = plans.plans

            session.execute(delete(RequestPlan).where(RequestPlan.request_id == repair_request.id))
            for plan in plans:
                session.add(
                    RequestPlan(
                        request_id=repair_request.id,
                        plan_code=plan['plan_code'],
                        title=plan['title'],
                        summary=plan['summary'],
                        content_json=plan,
                        is_base_for_final=0,
                    )
                )

            repair_request.status = REQUEST_STATUS_PENDING_REVIEW
            job.status = JOB_DONE
            job.error_message = ''
            self.notifier.send_review_reminder(session, repair_request)
            session.commit()
        except Exception as exc:
            session.rollback()
            repair_request = session.get(RepairRequest, job.biz_id)
            job = session.get(AsyncJob, job.id)
            if not repair_request or not job:
                return
            repair_request.status = REQUEST_STATUS_FAILED
            job.status = JOB_FAILED if job.retry_count + 1 >= self.max_retry else JOB_PENDING
            job.retry_count += 1
            job.error_message = str(exc)
            session.commit()

    def _store_processing_result(
        self,
        session: Session,
        repair_request: RepairRequest,
        outcome: DeltaGenerationResult,
    ) -> None:
        """Persist the raw Delta processor result before workflow status mapping.

        The review table only needs candidate plans, but operators and tests need
        the original processor envelope to audit fallback/waiting decisions and
        reference-data snapshot IDs.
        """

        payload = outcome.result
        session.add(
            RequestProcessingResult(
                request_id=repair_request.id,
                processor_name=outcome.processor_name,
                processor_status=outcome.status,
                trace_id=str(payload.get('trace_id') or ''),
                data_snapshot_id=str(payload.get('data_snapshot_id') or ''),
                result_json=payload,
                analysis_json=payload.get('analysis'),
                order_json=payload.get('order'),
                human_fallback_json=payload.get('human_fallback'),
                waiting_spare_json=payload.get('waiting_spare'),
                errors_json=payload.get('errors') or [],
            )
        )

    @staticmethod
    def _format_processor_error(outcome: DeltaGenerationResult) -> str:
        """Return a compact error string for async-job retry bookkeeping."""

        errors = outcome.result.get('errors') or []
        if not errors:
            return 'Delta processor returned failed without details'
        first = errors[0] if isinstance(errors[0], dict) else {'message': str(errors[0])}
        return str(first.get('user_message') or first.get('message') or 'Delta processor failed')


class WaitingSpareReprocessService:
    """Enqueue safe reruns for requests blocked by spare inventory.

    The external inventory refresh process is intentionally outside this service.
    This service only compares the latest stored processor snapshot with the
    current snapshot id and creates idempotent reprocess jobs for requests still
    in `WAITING_SPARE`.
    """

    def enqueue_single(self, session: Session, request_id: int, *, reason: str = 'manual_reprocess') -> dict[str, Any]:
        """Create one reprocess job for a waiting-spare request."""

        repair_request = session.get(RepairRequest, request_id)
        if not repair_request:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='请求不存在')
        if repair_request.status != REQUEST_STATUS_WAITING_SPARE:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='当前请求不处于待备件状态')
        if self._has_work_order(session, request_id):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='已有工单的请求不能重新处理')
        if self._has_active_reprocess_job(session, request_id):
            return {'request_id': request_id, 'enqueued': 0, 'reason': '已有待处理重跑任务'}

        job = AsyncJob(
            job_type=JOB_TYPE_REPROCESS_WAITING_SPARE,
            biz_id=request_id,
            status=JOB_PENDING,
            error_message=reason,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        return {'request_id': request_id, 'job_id': job.id, 'enqueued': 1, 'reason': reason}

    def enqueue_due_requests(
        self,
        session: Session,
        *,
        current_snapshot_id: str,
        reason: str = 'scheduled_inventory_refresh',
        limit: int = 100,
    ) -> dict[str, Any]:
        """Enqueue waiting-spare requests whose latest result used an older snapshot."""

        requests = session.scalars(
            select(RepairRequest)
            .where(RepairRequest.status == REQUEST_STATUS_WAITING_SPARE)
            .order_by(RepairRequest.created_at.asc())
            .limit(limit)
        ).all()
        enqueued: list[int] = []
        skipped: list[dict[str, Any]] = []
        for repair_request in requests:
            latest_result = self._latest_processing_result(session, repair_request.id)
            latest_snapshot_id = latest_result.data_snapshot_id if latest_result else ''
            if latest_snapshot_id == current_snapshot_id:
                skipped.append({'request_id': repair_request.id, 'reason': 'snapshot_unchanged'})
                continue
            if self._has_work_order(session, repair_request.id):
                skipped.append({'request_id': repair_request.id, 'reason': 'has_work_order'})
                continue
            if self._has_active_reprocess_job(session, repair_request.id):
                skipped.append({'request_id': repair_request.id, 'reason': 'active_job_exists'})
                continue
            session.add(
                AsyncJob(
                    job_type=JOB_TYPE_REPROCESS_WAITING_SPARE,
                    biz_id=repair_request.id,
                    status=JOB_PENDING,
                    error_message=reason,
                )
            )
            enqueued.append(repair_request.id)
        session.commit()
        return {
            'current_snapshot_id': current_snapshot_id,
            'scanned': len(requests),
            'enqueued': len(enqueued),
            'request_ids': enqueued,
            'skipped': skipped,
        }

    @staticmethod
    def _latest_processing_result(session: Session, request_id: int) -> RequestProcessingResult | None:
        return session.scalars(
            select(RequestProcessingResult)
            .where(RequestProcessingResult.request_id == request_id)
            .order_by(RequestProcessingResult.created_at.desc())
        ).first()

    @staticmethod
    def _has_work_order(session: Session, request_id: int) -> bool:
        count = session.scalar(select(func.count(WorkOrder.id)).where(WorkOrder.request_id == request_id)) or 0
        return count > 0

    @staticmethod
    def _has_active_reprocess_job(session: Session, request_id: int) -> bool:
        count = session.scalar(
            select(func.count(AsyncJob.id)).where(
                AsyncJob.biz_id == request_id,
                AsyncJob.job_type == JOB_TYPE_REPROCESS_WAITING_SPARE,
                AsyncJob.status.in_((JOB_PENDING, JOB_RUNNING)),
            )
        ) or 0
        return count > 0


class ReviewService:
    """Finalize review decisions and create work orders.

    This service encapsulates the most business-sensitive transition in the MVP:
    the point where a human confirms the final plan and the request becomes an
    actionable work order.
    """

    def __init__(self, notifier: NotificationService) -> None:
        self.notifier = notifier

    def submit_decision(self, session: Session, request_id: int, payload: ReviewDecisionSubmit) -> dict[str, Any]:
        repair_request = session.get(RepairRequest, request_id)
        if not repair_request:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='请求不存在')
        if repair_request.status != REQUEST_STATUS_PENDING_REVIEW:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='当前请求不处于待审核状态')

        plans = session.scalars(select(RequestPlan).where(RequestPlan.request_id == request_id)).all()
        plan_map = {plan.plan_code: plan.content_json for plan in plans}
        final_plan = self._build_final_plan(plan_map, payload)

        decision = ReviewDecision(
            request_id=request_id,
            decision_type=payload.decision_type,
            base_plan_code=payload.base_plan_code,
            final_plan_json=final_plan,
            reviewer_user_id=payload.reviewer_user_id,
            reviewer_name=payload.reviewer_name,
            comment=payload.comment,
        )
        session.add(decision)

        repair_request.status = REQUEST_STATUS_COMPLETED
        repair_request.selected_plan_code = payload.base_plan_code
        repair_request.final_plan_json = final_plan

        work_order = WorkOrder(
            work_order_no=f'WO{_now_compact()}{uuid.uuid4().hex[:4].upper()}',
            request_id=request_id,
            status=WORK_ORDER_DISPATCHED,
            engineer_name=final_plan['engineer_name'],
            engineer_wecom_userid=final_plan.get('engineer_wecom_userid', ''),
            scheduled_at=final_plan['scheduled_at'],
            task_content=final_plan['task_content'],
            final_plan_snapshot_json=final_plan,
            dispatch_count=1,
        )
        session.add(work_order)
        session.flush()

        session.add(
            WorkOrderEvent(
                work_order_id=work_order.id,
                event_type='CREATED',
                before_json=None,
                after_json={
                    'engineer_name': work_order.engineer_name,
                    'scheduled_at': work_order.scheduled_at,
                    'task_content': work_order.task_content,
                },
                operator_name=payload.reviewer_name,
                remark='审核完成后自动生成工单',
            )
        )
        self.notifier.send_work_order_dispatch(session, work_order)
        session.commit()
        session.refresh(work_order)
        return {
            'request_id': repair_request.id,
            'request_status': repair_request.status,
            'work_order_id': work_order.id,
            'work_order_no': work_order.work_order_no,
        }

    def _build_final_plan(self, plan_map: dict[str, dict], payload: ReviewDecisionSubmit) -> dict:
        if payload.decision_type == 'CUSTOM':
            if not payload.base_plan_code or payload.base_plan_code not in plan_map:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='自定义方案必须指定有效的基础方案')
            if not payload.final_plan:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='自定义方案必须提交最终内容')
            base_plan = dict(plan_map[payload.base_plan_code])
            # Ignore blank overrides so dispatchers can edit only the fields they
            # care about without accidentally erasing engineer, time, or task info.
            cleaned_override = {
                key: value
                for key, value in payload.final_plan.items()
                if value not in (None, '')
            }
            base_plan.update(cleaned_override)
            base_plan['plan_code'] = payload.base_plan_code
            engineer_name, engineer_wecom_userid = _normalize_internal_engineer_assignment(
                self.notifier.settings,
                str(base_plan.get('engineer_name', '')),
                str(base_plan.get('engineer_wecom_userid', '')),
            )
            base_plan['engineer_name'] = engineer_name
            base_plan['engineer_wecom_userid'] = engineer_wecom_userid
            self._apply_default_scheduled_at(base_plan)
            self._validate_dispatchable_plan(base_plan)
            return base_plan

        selected_code = payload.decision_type.removeprefix('USE_')
        if selected_code not in plan_map:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='所选方案不存在')
        payload.base_plan_code = selected_code
        selected_plan = dict(plan_map[selected_code])
        engineer_name, engineer_wecom_userid = _normalize_internal_engineer_assignment(
            self.notifier.settings,
            str(selected_plan.get('engineer_name', '')),
            str(selected_plan.get('engineer_wecom_userid', '')),
        )
        selected_plan['engineer_name'] = engineer_name
        selected_plan['engineer_wecom_userid'] = engineer_wecom_userid
        self._apply_default_scheduled_at(selected_plan)
        self._validate_dispatchable_plan(selected_plan)
        return selected_plan

    def _apply_default_scheduled_at(self, plan: dict[str, Any]) -> None:
        """Temporarily default missing dispatch time so review can create a work order."""

        if plan.get('scheduled_at'):
            return
        timezone_name = getattr(getattr(self.notifier.settings, 'app', None), 'timezone', 'Asia/Shanghai') or 'Asia/Shanghai'
        try:
            tz = ZoneInfo(str(timezone_name))
        except ZoneInfoNotFoundError:
            tz = ZoneInfo('Asia/Shanghai')
        scheduled_date = (datetime.now(tz).date() + timedelta(days=1)).isoformat()
        plan['scheduled_at'] = f'{scheduled_date} 09:00:00'
        plan['scheduled_at_defaulted'] = True
        note = '派工时间由系统临时默认生成，请调度员后续确认。'
        task_content = str(plan.get('task_content') or '').strip()
        if task_content and note not in task_content:
            plan['task_content'] = f'{task_content}\n{note}'

    @staticmethod
    def _validate_dispatchable_plan(plan: dict[str, Any]) -> None:
        """Ensure a final plan can create a work order visible to engineers.

        Engineer portals filter by `engineer_wecom_userid`, not display name. A
        plan with only a placeholder name such as "待分配" would create a work
        order that dispatchers can see but no engineer can own. Rejecting it here
        forces the dispatcher to switch to a custom plan and choose a configured
        engineer before the work order is created.
        """

        for required_key in ('engineer_name', 'task_content'):
            if not plan.get(required_key):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f'最终方案缺少必要字段: {required_key}')


class WorkOrderService:
    """Query and update work orders visible to internal operators.

    Admins and dispatchers share the overview and redispatch capabilities, while
    engineers use the same service through narrower methods that enforce
    self-ownership before changing status.
    """

    def __init__(self, notifier: NotificationService) -> None:
        self.notifier = notifier

    def list_work_orders(self, session: Session, status_filter: str | None = None, engineer_name: str | None = None) -> list[dict[str, Any]]:
        query = select(WorkOrder).order_by(WorkOrder.created_at.desc())
        if status_filter:
            query = query.where(WorkOrder.status == status_filter)
        if engineer_name:
            query = query.where(WorkOrder.engineer_name.contains(engineer_name))
        work_orders = session.scalars(query).all()
        return [self.serialize_work_order(item) for item in work_orders]

    def list_work_orders_for_phone(self, session: Session, phone: str) -> list[dict[str, Any]]:
        """List work orders related to repair requests submitted by a phone number.

        This lightweight lookup is used by the mini program so customers or test
        operators can inspect downstream work orders without requiring a full
        account system in the MVP.
        """

        query = (
            select(WorkOrder)
            .join(RepairRequest, WorkOrder.request_id == RepairRequest.id)
            .where(RepairRequest.customer_phone == phone)
            .order_by(WorkOrder.created_at.desc())
        )
        work_orders = session.scalars(query).all()
        return [self.serialize_work_order(item) for item in work_orders]

    def list_work_orders_for_engineer(
        self,
        session: Session,
        engineer_userid: str,
        status_filter: str | None = None,
    ) -> list[dict[str, Any]]:
        """List work orders assigned to one engineer identified by WeCom userid.

        This method powers the dedicated engineer portal. Filtering by the
        persisted `engineer_wecom_userid` allows the UI to remain stateless while
        still enforcing that engineers only see their own assignments.
        """

        query = (
            select(WorkOrder)
            .where(WorkOrder.engineer_wecom_userid == engineer_userid)
            .order_by(WorkOrder.created_at.desc())
        )
        if status_filter:
            query = query.where(WorkOrder.status == status_filter)
        work_orders = session.scalars(query).all()
        return [self.serialize_work_order(item) for item in work_orders]

    def get_work_order_detail(self, session: Session, work_order_id: int) -> dict[str, Any]:
        work_order = session.get(WorkOrder, work_order_id)
        if not work_order:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='工单不存在')
        events = session.scalars(select(WorkOrderEvent).where(WorkOrderEvent.work_order_id == work_order_id).order_by(WorkOrderEvent.created_at.desc())).all()
        request_record = session.get(RepairRequest, work_order.request_id)
        return {
            'work_order': self.serialize_work_order(work_order),
            'request': _request_to_summary(request_record).model_dump() if request_record else None,
            'events': [
                {
                    'id': event.id,
                    'event_type': event.event_type,
                    'before': event.before_json,
                    'after': event.after_json,
                    'operator_name': event.operator_name,
                    'remark': event.remark,
                    'created_at': _serialize_dt(event.created_at),
                }
                for event in events
            ],
        }

    def get_work_order_detail_for_engineer(self, session: Session, work_order_id: int, engineer_userid: str) -> dict[str, Any]:
        """Return one work order detail only if it belongs to the engineer.

        The ownership check lives in the service so any future engineer-specific
        route or batch action reuses the same rule and failure behavior.
        """

        work_order = session.get(WorkOrder, work_order_id)
        if not work_order:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='工单不存在')
        if work_order.engineer_wecom_userid != engineer_userid:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='当前账号无权查看该工单')
        return self.get_work_order_detail(session, work_order_id)

    def update_progress_for_engineer(
        self,
        session: Session,
        work_order_id: int,
        payload: WorkOrderProgressUpdate,
        *,
        engineer_userid: str,
        engineer_name: str,
    ) -> dict[str, Any]:
        """Advance one engineer-owned work order to `IN_PROGRESS` or `DONE`.

        The method centralizes the allowed state transitions so both the API and
        future automated checks share the same guardrails. Engineers cannot edit
        ownership, schedule, or task content here; they only report execution
        progress plus a short site note.
        """

        work_order = session.get(WorkOrder, work_order_id)
        if not work_order:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='工单不存在')
        if work_order.engineer_wecom_userid != engineer_userid:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='当前账号无权操作该工单')
        if work_order.status == WORK_ORDER_CANCELLED:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='已取消工单不能再更新进度')
        if work_order.status == WORK_ORDER_DONE:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='已完成工单不能重复更新')
        if payload.status == WORK_ORDER_DONE and work_order.status not in {WORK_ORDER_DISPATCHED, WORK_ORDER_IN_PROGRESS}:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='当前工单状态不允许直接完成')

        before_json = {
            'status': work_order.status,
            'engineer_name': work_order.engineer_name,
            'scheduled_at': work_order.scheduled_at,
            'task_content': work_order.task_content,
        }
        work_order.status = payload.status
        after_json = {
            'status': work_order.status,
            'engineer_name': work_order.engineer_name,
            'scheduled_at': work_order.scheduled_at,
            'task_content': work_order.task_content,
        }
        session.add(
            WorkOrderEvent(
                work_order_id=work_order.id,
                event_type='PROGRESS_UPDATED',
                before_json=before_json,
                after_json=after_json,
                operator_name=engineer_name,
                remark=payload.remark,
            )
        )
        session.commit()
        session.refresh(work_order)
        return self.serialize_work_order(work_order)

    def redispatch(self, session: Session, work_order_id: int, payload: RedispatchRequest, operator_name: str) -> dict[str, Any]:
        work_order = session.get(WorkOrder, work_order_id)
        if not work_order:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='工单不存在')
        if work_order.status in {WORK_ORDER_DONE, WORK_ORDER_CANCELLED}:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='当前工单不可修改')

        before_json = {
            'engineer_name': work_order.engineer_name,
            'engineer_wecom_userid': work_order.engineer_wecom_userid,
            'scheduled_at': work_order.scheduled_at,
            'task_content': work_order.task_content,
            'dispatch_count': work_order.dispatch_count,
        }

        engineer_name, engineer_wecom_userid = _normalize_internal_engineer_assignment(
            self.notifier.settings,
            payload.engineer_name,
            payload.engineer_wecom_userid,
        )
        work_order.engineer_name = engineer_name
        work_order.engineer_wecom_userid = engineer_wecom_userid
        work_order.scheduled_at = payload.scheduled_at
        if payload.task_content:
            work_order.task_content = payload.task_content
        work_order.dispatch_count += 1
        work_order.status = WORK_ORDER_DISPATCHED

        after_json = {
            'engineer_name': work_order.engineer_name,
            'engineer_wecom_userid': work_order.engineer_wecom_userid,
            'scheduled_at': work_order.scheduled_at,
            'task_content': work_order.task_content,
            'dispatch_count': work_order.dispatch_count,
        }
        session.add(
            WorkOrderEvent(
                work_order_id=work_order.id,
                event_type='REDISPATCHED',
                before_json=before_json,
                after_json=after_json,
                operator_name=operator_name,
                remark=payload.remark,
            )
        )
        self.notifier.send_work_order_dispatch(session, work_order, is_redispatch=True)
        session.commit()
        session.refresh(work_order)
        return self.serialize_work_order(work_order)

    def cancel(self, session: Session, work_order_id: int, payload: WorkOrderCancelRequest, operator_name: str) -> dict[str, Any]:
        """Cancel a work order that has not yet been completed.

        Cancellation is kept as a dedicated action instead of overloading
        redispatch so operators and audit logs can clearly distinguish between
        “change who will execute” and “stop execution entirely”.
        """

        work_order = session.get(WorkOrder, work_order_id)
        if not work_order:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='工单不存在')
        if work_order.status in {WORK_ORDER_DONE, WORK_ORDER_CANCELLED}:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='当前工单不可取消')

        before_json = {
            'status': work_order.status,
            'engineer_name': work_order.engineer_name,
            'engineer_wecom_userid': work_order.engineer_wecom_userid,
            'scheduled_at': work_order.scheduled_at,
            'task_content': work_order.task_content,
        }
        work_order.status = WORK_ORDER_CANCELLED
        after_json = {
            'status': work_order.status,
            'engineer_name': work_order.engineer_name,
            'engineer_wecom_userid': work_order.engineer_wecom_userid,
            'scheduled_at': work_order.scheduled_at,
            'task_content': work_order.task_content,
        }
        session.add(
            WorkOrderEvent(
                work_order_id=work_order.id,
                event_type='CANCELLED',
                before_json=before_json,
                after_json=after_json,
                operator_name=operator_name,
                remark=payload.remark,
            )
        )
        self.notifier.send_work_order_cancelled(session, work_order)
        session.commit()
        session.refresh(work_order)
        return self.serialize_work_order(work_order)

    @staticmethod
    def serialize_work_order(work_order: WorkOrder) -> dict[str, Any]:
        return {
            'id': work_order.id,
            'work_order_no': work_order.work_order_no,
            'request_id': work_order.request_id,
            'status': work_order.status,
            'engineer_name': work_order.engineer_name,
            'engineer_wecom_userid': work_order.engineer_wecom_userid,
            'scheduled_at': work_order.scheduled_at,
            'task_content': work_order.task_content,
            'dispatch_count': work_order.dispatch_count,
            'created_at': _serialize_dt(work_order.created_at),
            'updated_at': _serialize_dt(work_order.updated_at),
        }


class DashboardService:
    """Provide simple admin statistics derived from request and work order data."""

    def summary(self, session: Session) -> dict[str, int]:
        """Return dashboard counters for ops/admin portals.

        ``dispatched_work_orders`` is cumulative: every work order that has been
        dispatched at least once, regardless of whether it is still waiting,
        in progress, done, or cancelled. Status-specific buckets below remain
        mutually exclusive by current status.
        """

        return {
            'pending_review_requests': session.scalar(select(func.count(RepairRequest.id)).where(RepairRequest.status == REQUEST_STATUS_PENDING_REVIEW)) or 0,
            'completed_requests': session.scalar(select(func.count(RepairRequest.id)).where(RepairRequest.status == REQUEST_STATUS_COMPLETED)) or 0,
            'dispatched_work_orders': session.scalar(
                select(func.count(WorkOrder.id)).where(WorkOrder.status.in_(WORK_ORDER_DISPATCHED_PIPELINE_STATUSES))
            )
            or 0,
            'in_progress_work_orders': session.scalar(select(func.count(WorkOrder.id)).where(WorkOrder.status == WORK_ORDER_IN_PROGRESS)) or 0,
            'done_work_orders': session.scalar(select(func.count(WorkOrder.id)).where(WorkOrder.status == WORK_ORDER_DONE)) or 0,
        }
