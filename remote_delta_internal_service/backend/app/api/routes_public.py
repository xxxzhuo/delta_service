"""Public health plus mini-program endpoints for request submission and config.

The public API router is mounted by ``app.main`` under the configured
``server.api_base_path``. Keeping this module prefix-free lets one deployment
serve the same API under ``/api`` while another serves it under a company-page
namespace such as ``/custom_request/api``. The health router remains separate so
load balancers can keep using the stable top-level ``/health`` probe.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db
from app.core.config import Settings, build_public_runtime_config
from app.schemas.api import AttachmentUploadResponse, RepairRequestCreate, RuntimeConfigResponse
from app.services.delta_reference_data import DeltaReferenceDataService
from app.services.request_flow import RequestService, WaitingSpareReprocessService, WorkOrderService, WorkerService
from app.services.notifications import NotificationService
from app.services.plans import build_plan_generator

health_router = APIRouter(tags=['public'])
router = APIRouter(tags=['public'])
request_service = RequestService()


@health_router.get('/health')
def healthcheck() -> dict[str, str]:
    """Simple readiness endpoint used by local deployment and tests."""

    return {'status': 'ok'}


@router.get('/public/runtime-config', response_model=RuntimeConfigResponse)
def get_runtime_config(settings: Settings = Depends(get_app_settings)) -> RuntimeConfigResponse:
    """Return the safe runtime configuration used by browser clients."""

    return RuntimeConfigResponse.model_validate(build_public_runtime_config(settings))


@router.get('/public/vehicles/lookup')
def lookup_vehicle(
    plate: str = Query(..., min_length=1),
    settings: Settings = Depends(get_app_settings),
) -> dict:
    """Look up vehicle and mine facts by plate/VIN for customer-side autofill."""

    snapshot = RequestService.lookup_vehicle_snapshot(settings, plate)
    if not snapshot:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='未找到车辆档案，请核对车牌号')
    return snapshot


@router.post('/mini/requests')
def create_mini_request(
    payload: RepairRequestCreate,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict:
    """Accept a mini-program repair request and enqueue background processing.

    Delta mode requires a vehicle identifier because the processor starts from
    the vehicle master table. The identifier can be a plate number or VIN.
    """

    if (
        settings.delta_processor.enabled
        and settings.delta_processor.mode == 'delta'
        and settings.delta_processor.require_vehicle_plate
        and not payload.vehicle_plate.strip()
    ):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Delta 处理模式下必须填写车牌号或车架号')
    return request_service.create_request(session, payload, settings=settings)


@router.post('/mini/attachments', response_model=AttachmentUploadResponse)
def upload_mini_attachment(
    file: UploadFile = File(...),
    settings: Settings = Depends(get_app_settings),
) -> AttachmentUploadResponse:
    """Persist one customer attachment and return its public metadata.

    Files are stored on the shared local volume in the MVP so mini-program flows
    can exercise a real upload path without adding cloud storage yet. The
    returned URL is stable and can later be replaced by COS/CDN paths with no
    payload contract change.
    """

    if not file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='缺少附件文件名')

    upload_dir = Path(settings.storage.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_ext = Path(file.filename).suffix
    safe_name = f"{uuid.uuid4().hex}{file_ext}"
    target_path = upload_dir / safe_name

    with target_path.open('wb') as buffer:
        shutil.copyfileobj(file.file, buffer)
    size = target_path.stat().st_size
    return AttachmentUploadResponse(
        name=file.filename,
        url=f"{settings.attachment_base_url.rstrip('/')}/{safe_name}",
        size=size,
    )


@router.get('/mini/requests')
def list_mini_requests(
    phone: str | None = Query(default=None),
    session: Session = Depends(get_db),
) -> list[dict]:
    """List mini-program requests for a phone number or mock account."""

    return request_service.list_requests(session, phone=phone)


@router.get('/mini/requests/{request_id}')
def get_mini_request_detail(
    request_id: int,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict:
    """Return one request detail for mini-program status tracking pages."""

    return request_service.get_request_detail(session, request_id, settings=settings)


@router.get('/mini/work-orders')
def list_mini_work_orders(
    phone: str = Query(...),
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> list[dict]:
    """List work orders related to requests from a specific phone number."""

    service = WorkOrderService(NotificationService(settings))
    return service.list_work_orders_for_phone(session, phone=phone)


@router.get('/mini/work-orders/{work_order_id}')
def get_mini_work_order_detail(
    work_order_id: int,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict:
    """Return one work order detail for mini-program inspection pages."""

    service = WorkOrderService(NotificationService(settings))
    return service.get_work_order_detail(session, work_order_id)


@router.post('/internal/worker/run-once')
def run_worker_once(
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, int]:
    """Run one local worker cycle.

    This endpoint exists to simplify local demos and integration tests. In real
    deployment the dedicated worker process runs the same service logic.
    """

    worker_service = WorkerService(build_plan_generator(settings), NotificationService(settings), max_retry=settings.worker.max_retry)
    processed = worker_service.process_pending_jobs(session, limit=settings.worker.batch_size)
    return {'processed_jobs': processed}


@router.post('/internal/worker/enqueue-waiting-spare-reprocess')
def enqueue_waiting_spare_reprocess(
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, object]:
    """Queue waiting-spare requests after the daily inventory snapshot refresh."""

    snapshot = DeltaReferenceDataService(settings).current_snapshot()
    service = WaitingSpareReprocessService()
    return service.enqueue_due_requests(
        session,
        current_snapshot_id=snapshot.snapshot_id,
        reason='scheduled_inventory_refresh',
        limit=settings.worker.batch_size,
    )
