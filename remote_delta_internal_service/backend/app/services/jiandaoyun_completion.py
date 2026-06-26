"""Write completed repair work orders back to Jiandaoyun."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.models.entities import NotificationLog, RepairRequest, ReviewDecision, WorkOrder
from app.services.delta_reference_data import DeltaReferenceDataService
from delta_customer_request.core.vehicle_plate import normalize_vehicle_plate


def _serialize_dt(value: datetime | None) -> str:
    return value.isoformat(sep=' ', timespec='seconds') if value else ''


def _yes_no(value: Any) -> str:
    return '是' if bool(value) else '否'


class JiandaoyunCompletedWorkOrderSyncService:
    """Create a Jiandaoyun form record when a work order reaches DONE."""

    def __init__(self, settings) -> None:
        self.settings = settings

    def sync_completed_work_order(self, session: Session, work_order: WorkOrder) -> None:
        jdy_settings = self.settings.jiandaoyun
        if not jdy_settings.completed_work_order_enabled:
            return
        if not jdy_settings.api_key or not jdy_settings.app_id or not jdy_settings.completed_work_order_form:
            return
        if not jdy_settings.completed_work_order_field_map:
            return

        request_record = session.get(RepairRequest, work_order.request_id)
        if not request_record:
            return

        decision = (
            session.query(ReviewDecision)
            .filter(ReviewDecision.request_id == request_record.id)
            .order_by(ReviewDecision.created_at.desc())
            .first()
        )
        aliases = self._build_alias_payload(request_record, work_order, decision)
        fields = {
            widget_id: aliases[alias]
            for alias, widget_id in jdy_settings.completed_work_order_field_map.items()
            if widget_id and alias in aliases and aliases[alias] not in (None, '')
        }
        if not fields:
            return

        log = NotificationLog(
            biz_type='jiandaoyun_completed_work_order',
            biz_id=work_order.id,
            receiver=jdy_settings.completed_work_order_form,
            message_type='form_create',
            status='PENDING',
            request_payload={
                'app_id': jdy_settings.app_id,
                'entry_id': jdy_settings.completed_work_order_form,
                'fields': fields,
            },
            response_payload={},
        )
        session.add(log)
        session.flush()

        try:
            from jdy_client import JdyClient, JdyCredentials

            credentials = JdyCredentials(api_key=jdy_settings.api_key, host=jdy_settings.host)
            with JdyClient(credentials) as client:
                response = client.create_record(
                    app_id=jdy_settings.app_id,
                    entry_id=jdy_settings.completed_work_order_form,
                    fields=fields,
                    is_start_workflow=jdy_settings.completed_work_order_start_workflow,
                    is_start_trigger=jdy_settings.completed_work_order_start_trigger,
                )
            log.status = 'SENT'
            log.response_payload = response
        except Exception as exc:
            log.status = 'FAILED'
            log.response_payload = {
                'error_type': type(exc).__name__,
                'error': str(exc),
            }

    def _build_alias_payload(
        self,
        request_record: RepairRequest,
        work_order: WorkOrder,
        decision: ReviewDecision | None,
    ) -> dict[str, Any]:
        final_plan = work_order.final_plan_snapshot_json or {}
        decision_plan = decision.final_plan_json if decision else {}
        business_snapshot = final_plan.get('business_snapshot') if isinstance(final_plan.get('business_snapshot'), dict) else {}
        materials = (
            final_plan.get('materials')
            or business_snapshot.get('materials')
            or self._materials_from_spare_required((final_plan.get('delta_order') or {}).get('spare_required'))
            or []
        )
        if not business_snapshot:
            business_snapshot = self._reference_business_snapshot(request_record, materials)
        vehicle_snapshot = business_snapshot.get('vehicle') if isinstance(business_snapshot.get('vehicle'), dict) else {}
        customer_snapshot = business_snapshot.get('customer') if isinstance(business_snapshot.get('customer'), dict) else {}
        repair_snapshot = business_snapshot.get('repair') if isinstance(business_snapshot.get('repair'), dict) else {}
        review_comment = decision.comment if decision else ''
        reviewer_name = decision.reviewer_name if decision else ''
        reviewed_at = _serialize_dt(decision.created_at) if decision else ''
        completed_at = _serialize_dt(work_order.updated_at)
        task_content = work_order.task_content or ''
        repair_plan = (
            repair_snapshot.get('repair_plan')
            or final_plan.get('repair_plan')
            or final_plan.get('summary')
            or decision_plan.get('summary')
            or task_content
        )
        return {
            'request_no': request_record.request_no,
            'work_order_no': work_order.work_order_no,
            'submission_type': request_record.problem_type,
            'vehicle_plate': request_record.vehicle_plate or '',
            'mine_name': customer_snapshot.get('mine_name') or request_record.location,
            'vin': vehicle_snapshot.get('vin') or '',
            'car_type': vehicle_snapshot.get('car_type') or '',
            'acceptance_date': '',
            'warranty_expire_date': vehicle_snapshot.get('warranty_expire_date') or '',
            'valid_warranty': _yes_no(vehicle_snapshot.get('valid_warranty')) if vehicle_snapshot.get('valid_warranty') is not None else '',
            'current_miles': vehicle_snapshot.get('current_miles') or '',
            'service_suspension': _yes_no(request_record.service_suspension),
            'suspension_start_time': '',
            'safety_issue': '',
            'problem_desc': request_record.problem_desc,
            'mine_engineer': customer_snapshot.get('mine_engineer') or '',
            'reporter': request_record.customer_name,
            'request_date': _serialize_dt(request_record.created_at),
            'needs_spares': '是' if final_plan.get('materials') else '',
            'spares': JiandaoyunCompletedWorkOrderSyncService._format_materials(materials),
            'review_status': '通过',
            'review_comment': review_comment,
            'reviewer_name': reviewer_name,
            'reviewed_at': reviewed_at,
            'warehouse': business_snapshot.get('warehouse') or customer_snapshot.get('warehouse') or self._material_warehouses(materials),
            'repair_plan': repair_plan,
            'dispatch_senior_engineer': '是',
            'dispatcher_name': reviewer_name,
            'dispatched_at': _serialize_dt(work_order.created_at),
            'engineer_name': work_order.engineer_name,
            'engineer_wecom_userid': work_order.engineer_wecom_userid,
            'accepted_at': '',
            'repair_result_feedback': task_content,
            'completed_at': completed_at,
            'fault_type': repair_snapshot.get('fault_type') or request_record.problem_type,
            'old_software_version': '',
            'new_software_version': '',
            'saving_note': '',
            'repair_reporter': work_order.engineer_name,
            'repair_reported_at': completed_at,
            'service_duration': '',
            'handling_method': '现场维修',
            'suspension_duration': '',
            'has_remaining_materials': '',
            'repair_result_confirmed': '已确认',
            'result_confirm_comment': '',
            'confirm_person': work_order.engineer_name,
            'repair_confirmed_at': completed_at,
        }

    def _reference_business_snapshot(self, request_record: RepairRequest, materials: list[dict[str, Any]]) -> dict[str, Any]:
        """Best-effort live lookup for old work orders that lack plan snapshots."""

        try:
            snapshot = DeltaReferenceDataService(self.settings).current_snapshot()
        except Exception:
            return {}
        vehicle_key = normalize_vehicle_plate(request_record.vehicle_plate)
        vehicle = dict(snapshot.vehicles.get(vehicle_key) or {})
        customer_name = vehicle.get('customer_name') or request_record.customer_name
        customer = dict(snapshot.customers.get(customer_name) or {})
        return {
            'snapshot_id': snapshot.snapshot_id,
            'snapshot_source': snapshot.source,
            'snapshot_fetched_at': snapshot.fetched_at,
            'vehicle': {
                'vehicle_plate': vehicle.get('vehicle_plate') or request_record.vehicle_plate or '',
                'vin': vehicle.get('entity_id') or '',
                'car_type': vehicle.get('car_type') or '',
                'date_delivered': vehicle.get('date_delivered') or '',
                'warranty_expire_date': vehicle.get('date_warranty_expire') or '',
                'valid_warranty': vehicle.get('valid_warranty'),
                'current_miles': vehicle.get('current_miles'),
            },
            'customer': {
                'customer_name': customer_name,
                'company_name': customer.get('company_name') or '',
                'mine_name': customer.get('customer_name') or customer_name,
                'location': customer.get('location') or '',
                'warehouse': customer.get('warehouse') or '',
                'mine_engineer': customer.get('senior_maintenance') or customer.get('junior_maintenance') or '',
            },
            'materials': materials,
            'warehouse': self._material_warehouses(materials) or customer.get('warehouse') or '',
            'repair': {},
        }

    @staticmethod
    def _format_materials(materials: Any) -> str:
        if not isinstance(materials, list):
            return ''
        rows: list[str] = []
        for item in materials:
            if not isinstance(item, dict):
                continue
            name = item.get('name') or item.get('spare_name') or item.get('material_name') or ''
            code = item.get('new_code') or item.get('code') or item.get('spare_code') or item.get('material_code') or ''
            quantity = item.get('quantity') or item.get('qty') or ''
            warehouse = item.get('warehouse') or ''
            rows.append(' '.join(str(part) for part in (code, name, quantity, warehouse) if part not in (None, '')))
        return '\n'.join(rows)

    @staticmethod
    def _materials_from_spare_required(spares: Any) -> list[dict[str, Any]]:
        if not isinstance(spares, dict):
            return []
        rows: list[dict[str, Any]] = []
        for code, item in spares.items():
            if not isinstance(item, dict):
                rows.append({'code': str(code), 'name': str(item), 'quantity': 1})
                continue
            raw_code = str(code or item.get('code') or item.get('material_code') or '').strip()
            rows.append(
                {
                    'code': raw_code,
                    'new_code': item.get('new_code') or raw_code,
                    'name': item.get('new_name') or item.get('name') or item.get('description') or raw_code,
                    'quantity': item.get('quantity') or item.get('qty') or 1,
                    'warehouse': item.get('warehouse_info') or item.get('warehouse') or '',
                }
            )
        return rows

    @staticmethod
    def _material_warehouses(materials: Any) -> str:
        if not isinstance(materials, list):
            return ''
        warehouses = []
        for item in materials:
            if isinstance(item, dict) and item.get('warehouse') and item.get('warehouse') not in warehouses:
                warehouses.append(str(item.get('warehouse')))
        return ' / '.join(warehouses)
