"""Build final `order.json` payloads."""

from __future__ import annotations

from typing import Any

from ..io.excel_io import join_location, safe_float, safe_int
from ..schemas import RequestPayload


def _order_spares(spares: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Render order spare lines with both spare and latest codes."""

    rendered: dict[str, dict[str, Any]] = {}
    for code, payload in spares.items():
        pricing = payload.get("pricing_info", {})
        rendered[code] = {
            "spare_code": code,
            "name": payload.get("name"),
            "new_name": pricing.get("new_name") or payload.get("name"),
            "new_code": payload.get("new_code"),
            "quantity": safe_int(payload.get("quantity"), default=1),
            "subsystem": payload.get("subsystem") or pricing.get("subsystem"),
            "pricing_info": {
                "unit_price": safe_float(pricing.get("unit_price")),
                "labor_price": safe_float(pricing.get("labor_price")),
                "total_price": safe_float(pricing.get("total_price")),
            },
            "warehouse": payload.get("warehouse_info"),
        }
    return rendered


def build_order(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    customer_info: dict[str, Any],
    analysis: dict[str, Any],
    selected_proposal: dict[str, Any],
) -> dict[str, Any]:
    """Return the final statement_1 order payload."""

    return {
        "order_id": f"ORD-{request.request_id}",
        "order_date": request.request_date,
        "request_id": request.request_id,
        "request_date": request.request_date,
        "car_id": request.car_id,
        "description": request.description,
        "service_suspension": request.service_suspension,
        "emregency_grade": analysis.get("emregency_grade"),
        "importance_grade": analysis.get("importance_grade"),
        "issue_type": analysis.get("issue_type"),
        "customer_name": customer_info.get("customer_name"),
        "customer_address": join_location(customer_info.get("province"), customer_info.get("city"), customer_info.get("county")),
        "car_type": car_info.get("car_type"),
        "entity_id": car_info.get("entity_id"),
        "date_delivered": car_info.get("date_delivered"),
        "date_warranty_expire": car_info.get("date_warranty_expire"),
        "current_miles": safe_int(car_info.get("current_miles"), default=0),
        "battery": car_info.get("battery"),
        "confirmed_issue": analysis.get("confirmed_issue"),
        "repair_plan": analysis.get("repair_plan"),
        "spare_required": _order_spares(analysis.get("spare_required", {})),
        "proposal": {
            "scheduled_date": selected_proposal.get("scheduled_date"),
            "staff": selected_proposal.get("staff"),
            "distance": selected_proposal.get("distance"),
            "total_cost": selected_proposal.get("total_cost"),
            "material_revenue": selected_proposal.get("material_revenue"),
            "onsite_service_fee": selected_proposal.get("onsite_service_fee"),
            "distance_surcharge": selected_proposal.get("distance_surcharge"),
            "travel_fee": selected_proposal.get("travel_fee"),
            "total_revenue": selected_proposal.get("total_revenue"),
            "total_profit": selected_proposal.get("total_profit"),
        },
    }
