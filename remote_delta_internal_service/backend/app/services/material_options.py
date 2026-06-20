"""Material-option lookup for dispatcher review screens.

The Delta processor can propose spare parts automatically, but dispatchers need
to correct that list before a work order is created. This service exposes the
current vehicle model's parts sheet as a small API payload consumed by the
ops-web review form. It deliberately reads the same reference-data snapshot as
the processor so manual edits and automatic analysis use one consistent data
source.
"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.entities import RepairRequest
from app.services.delta_reference_data import DeltaReferenceDataService
from delta_customer_request.core.vehicle_plate import normalize_vehicle_plate
from delta_customer_request.core.material.car_spares_cache import select_parts_sheet
from delta_customer_request.core.observability import ArtifactManifest


class MaterialOptionService:
    """Return vehicle-specific material options for custom review decisions."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.reference_data_service = DeltaReferenceDataService(settings)

    def list_for_request(self, session: Session, request_id: int) -> dict[str, Any]:
        """Return the current vehicle model's parts-sheet rows for one request.

        The frontend only needs code/name/sheet/standard quantity. If vehicle or
        parts-sheet lookup fails, the endpoint returns a clear operator-facing
        error instead of falling back to a global material list that could cause
        dispatchers to pick parts for the wrong model.
        """

        repair_request = session.get(RepairRequest, request_id)
        if not repair_request:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='请求不存在')
        if not self.settings.delta_processor.enabled or self.settings.delta_processor.mode != 'delta':
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='当前未启用 Delta 处理器，无法加载车型物料表')
        vehicle_key = normalize_vehicle_plate(repair_request.vehicle_plate)
        if not vehicle_key:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='当前请求缺少车牌号或车架号，无法加载车型物料表')

        try:
            snapshot = self.reference_data_service.current_snapshot()
        except FileNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=f'Delta 参考数据文件缺失：{exc}') from exc
        vehicle = snapshot.vehicles.get(vehicle_key)
        if not vehicle:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='未找到该车牌号或车架号对应的一车一档记录')

        manifest = ArtifactManifest()
        try:
            sheet_name, rows = select_parts_sheet(str(vehicle.get('car_type') or ''), snapshot.parts_catalog, manifest)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"未找到该车型对应的物料表，请人工确认车型和备件信息：{exc}",
            ) from exc
        options = [
            {
                'code': str(row.get('code') or '').strip(),
                'name': str(row.get('name') or '').strip(),
                'quantity': int(row.get('quantity') or 0),
                'sheet': row.get('sheet') or sheet_name,
            }
            for row in rows
            if str(row.get('code') or '').strip()
        ]
        return {
            'request_id': request_id,
            'vehicle_plate': vehicle_key,
            'car_type': vehicle.get('car_type') or '',
            'parts_sheet_name': sheet_name,
            'options': options,
            'warnings': list(manifest.warnings),
        }
