"""Engineer-facing endpoints for the dedicated personal work-order portal.

The engineer portal deliberately exposes a narrower API surface than the shared
ops portal: engineers can only list and inspect work orders assigned to their
own enterprise WeCom `userid`. ``app.main`` applies the configured API base path
so the same routes work both at ``/api`` and below a nested service namespace.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db, get_engineer_identity
from app.core.config import Settings
from app.services.notifications import NotificationService
from app.schemas.api import ScheduleAdjustmentSubmit, WorkOrderProgressUpdate
from app.services.request_flow import EngineerScheduleService, ScheduleAdjustmentService, WorkOrderService

router = APIRouter(prefix='/engineer', tags=['engineer'])


@router.get('/work-orders')
def list_my_work_orders(
    status: str | None = Query(default=None),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    engineer: dict = Depends(get_engineer_identity),
) -> list[dict]:
    """List work orders assigned to the current engineer only."""

    service = WorkOrderService(NotificationService(settings))
    return service.list_work_orders_for_engineer(session, engineer_userid=engineer['sub'], status_filter=status)


@router.get('/schedule')
def get_my_schedule(
    date_from: str | None = Query(default=None),
    date_to: str | None = Query(default=None),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    engineer: dict = Depends(get_engineer_identity),
) -> dict:
    """Return the current engineer's personal schedule matrix."""

    return EngineerScheduleService(settings).schedule(
        session,
        date_from=date_from,
        date_to=date_to,
        engineer_userid=engineer['sub'],
        engineer_name=engineer['name'],
    )


@router.post('/schedule/adjustment-requests')
def create_my_schedule_adjustment_request(
    payload: ScheduleAdjustmentSubmit,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    engineer: dict = Depends(get_engineer_identity),
) -> dict:
    """Submit a schedule adjustment request for the current engineer's work order."""

    service = ScheduleAdjustmentService(NotificationService(settings))
    return service.create_engineer_request(
        session,
        payload,
        engineer_userid=engineer['sub'],
        engineer_name=engineer['name'],
    )


@router.get('/work-orders/{work_order_id}')
def get_my_work_order_detail(
    work_order_id: int,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    engineer: dict = Depends(get_engineer_identity),
) -> dict:
    """Return one work order detail after verifying engineer ownership."""

    service = WorkOrderService(NotificationService(settings))
    return service.get_work_order_detail_for_engineer(session, work_order_id=work_order_id, engineer_userid=engineer['sub'])


@router.post('/work-orders/{work_order_id}/progress')
def update_my_work_order_progress(
    work_order_id: int,
    payload: WorkOrderProgressUpdate,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    engineer: dict = Depends(get_engineer_identity),
) -> dict:
    """Update status for one engineer-owned work order."""

    service = WorkOrderService(NotificationService(settings))
    return service.update_progress_for_engineer(
        session,
        work_order_id=work_order_id,
        payload=payload,
        engineer_userid=engineer['sub'],
        engineer_name=engineer['name'],
    )
