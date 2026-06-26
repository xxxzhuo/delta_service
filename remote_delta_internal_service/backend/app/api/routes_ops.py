"""Admin-facing endpoints for review, dashboard, and work order management.

``app.main`` applies the configured API base path when this router is included,
which keeps the ops API portable between root deployments and nested service
paths such as ``/custom_request/api``.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_admin_identity, get_app_settings, get_db
from app.core.config import Settings
from app.schemas.api import RedispatchRequest, ReprocessRequest, ReviewDecisionSubmit, ScheduleAdjustmentReview, ScheduleAdjustmentSubmit, WorkOrderCancelRequest
from app.services.material_options import MaterialOptionService
from app.services.notification_mode import get_notification_mode, set_notification_mode
from app.services.notifications import NotificationService
from app.services.request_flow import DashboardService, EngineerScheduleService, RequestService, ReviewService, ScheduleAdjustmentService, WaitingSpareReprocessService, WorkOrderService

router = APIRouter(prefix='/ops', tags=['ops'])
request_service = RequestService()
dashboard_service = DashboardService()


class NotificationModeSubmit(BaseModel):
    mode: str


@router.get('/reviews')
def list_reviews(
    status: str | None = Query(default='PENDING_REVIEW'),
    session: Session = Depends(get_db),
    _operator: dict = Depends(get_admin_identity),
) -> list[dict]:
    """List review requests, defaulting to the pending queue."""

    return request_service.list_requests(session, status_filter=status)


@router.get('/reviews/{request_id}')
def get_review_detail(
    request_id: int,
    session: Session = Depends(get_db),
    _operator: dict = Depends(get_admin_identity),
) -> dict:
    """Return one request plus its candidate plans and decisions."""

    return request_service.get_request_detail(session, request_id)


@router.post('/reviews/{request_id}/decision')
def submit_review_decision(
    request_id: int,
    payload: ReviewDecisionSubmit,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    operator: dict = Depends(get_admin_identity),
) -> dict:
    """Submit a human decision and generate a work order."""

    if not payload.reviewer_user_id:
        payload.reviewer_user_id = operator['sub']
    payload.reviewer_name = operator['name']
    review_service = ReviewService(NotificationService(settings))
    return review_service.submit_decision(session, request_id, payload)


@router.get('/requests')
def list_all_requests(
    status: str | None = Query(default=None),
    phone: str | None = Query(default=None),
    session: Session = Depends(get_db),
    _operator: dict = Depends(get_admin_identity),
) -> list[dict]:
    """List all repair requests for the admin dashboard."""

    return request_service.list_requests(session, status_filter=status, phone=phone)


@router.get('/requests/{request_id}')
def get_request_detail_for_ops(
    request_id: int,
    session: Session = Depends(get_db),
    _operator: dict = Depends(get_admin_identity),
) -> dict:
    """Return one full request detail payload for the ops request list modal.

    The request list itself intentionally stays lightweight for quick scanning,
    while this endpoint exposes the richer detail payload needed by the popup:
    request fields, attachments, candidate plans, review decisions, and related
    work orders.
    """

    return request_service.get_request_detail(session, request_id)


@router.get('/requests/{request_id}/material-options')
def get_request_material_options(
    request_id: int,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    _operator: dict = Depends(get_admin_identity),
) -> dict:
    """Return current-vehicle material options for custom review editing."""

    return MaterialOptionService(settings).list_for_request(session, request_id)


@router.post('/requests/{request_id}/reprocess')
def reprocess_waiting_spare_request(
    request_id: int,
    payload: ReprocessRequest,
    session: Session = Depends(get_db),
    _operator: dict = Depends(get_admin_identity),
) -> dict:
    """Queue one waiting-spare request for manual Delta reprocessing."""

    return WaitingSpareReprocessService().enqueue_single(session, request_id, reason=payload.reason)


@router.get('/dashboard/summary')
def get_dashboard_summary(
    session: Session = Depends(get_db),
    _operator: dict = Depends(get_admin_identity),
) -> dict[str, int]:
    """Return simple dashboard counters for requests and work orders."""

    return dashboard_service.summary(session)


@router.get('/notification-mode')
def get_current_notification_mode(
    settings: Settings = Depends(get_app_settings),
    _operator: dict = Depends(get_admin_identity),
) -> dict:
    """Return the current WeCom notification routing mode."""

    return get_notification_mode(settings)


@router.post('/notification-mode')
def update_notification_mode(
    payload: NotificationModeSubmit,
    settings: Settings = Depends(get_app_settings),
    operator: dict = Depends(get_admin_identity),
) -> dict:
    """Switch WeCom notification routing between internal-test and public modes."""

    return set_notification_mode(settings, payload.mode, updated_by=operator['sub'])


@router.get('/engineers/schedule')
def get_engineer_schedule(
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    _operator: dict = Depends(get_admin_identity),
) -> dict:
    """Return a simple engineer schedule matrix for the admin dashboard."""

    return EngineerScheduleService(settings).schedule(session, date_from=date_from, date_to=date_to)


@router.post('/schedule/adjustments')
def adjust_schedule_from_admin(
    payload: ScheduleAdjustmentSubmit,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    operator: dict = Depends(get_admin_identity),
) -> dict:
    """Apply a confirmed drag-and-drop schedule adjustment from the admin board."""

    service = ScheduleAdjustmentService(NotificationService(settings))
    return service.admin_adjust(session, payload, operator_name=operator['name'])


@router.get('/schedule/adjustment-requests')
def list_schedule_adjustment_requests(
    status: str | None = Query(default='PENDING'),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    _operator: dict = Depends(get_admin_identity),
) -> list[dict]:
    """List engineer schedule adjustment requests for admin review."""

    service = ScheduleAdjustmentService(NotificationService(settings))
    return service.list_requests(session, status_filter=status)


@router.post('/schedule/adjustment-requests/{request_id}/approve')
def approve_schedule_adjustment_request(
    request_id: int,
    payload: ScheduleAdjustmentReview,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    operator: dict = Depends(get_admin_identity),
) -> dict:
    """Approve one engineer schedule adjustment request."""

    service = ScheduleAdjustmentService(NotificationService(settings))
    return service.approve(session, request_id, payload, reviewer_name=operator['name'])


@router.post('/schedule/adjustment-requests/{request_id}/reject')
def reject_schedule_adjustment_request(
    request_id: int,
    payload: ScheduleAdjustmentReview,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    operator: dict = Depends(get_admin_identity),
) -> dict:
    """Reject one engineer schedule adjustment request."""

    service = ScheduleAdjustmentService(NotificationService(settings))
    return service.reject(session, request_id, payload, reviewer_name=operator['name'])


@router.get('/work-orders')
def list_work_orders(
    status: str | None = Query(default=None),
    engineer_name: str | None = Query(default=None),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    _operator: dict = Depends(get_admin_identity),
) -> list[dict]:
    """List work orders with optional filters."""

    service = WorkOrderService(NotificationService(settings))
    return service.list_work_orders(session, status_filter=status, engineer_name=engineer_name)


@router.get('/work-orders/{work_order_id}')
def get_work_order_detail(
    work_order_id: int,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    _operator: dict = Depends(get_admin_identity),
) -> dict:
    """Return a work order, its source request, and its event history."""

    service = WorkOrderService(NotificationService(settings))
    return service.get_work_order_detail(session, work_order_id)


@router.post('/work-orders/{work_order_id}/redispatch')
def redispatch_work_order(
    work_order_id: int,
    payload: RedispatchRequest,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    operator: dict = Depends(get_admin_identity),
) -> dict:
    """Update and redispatch a not-yet-finished work order."""

    service = WorkOrderService(NotificationService(settings))
    return service.redispatch(session, work_order_id, payload, operator_name=operator['name'])


@router.post('/work-orders/{work_order_id}/cancel')
def cancel_work_order(
    work_order_id: int,
    payload: WorkOrderCancelRequest,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    operator: dict = Depends(get_admin_identity),
) -> dict:
    """Cancel a not-yet-finished work order as an administrator action."""

    service = WorkOrderService(NotificationService(settings))
    return service.cancel(session, work_order_id, payload, operator_name=operator['name'])
