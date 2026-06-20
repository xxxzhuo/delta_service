"""Loader and request fixtures for grouped repair-history cases.

The repair-history workbook stores one after-sales request across a main row
and optional blank-id continuation rows for spare lines.  This module groups
those rows into one case object for matching, and also provides utilities for
turning a grouped historical case back into a frontend-style request payload for
capture/regression runs.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from openpyxl import load_workbook

from ..io.excel_io import bool_from_value, excelish_to_date_string, history_headers, safe_int


def _split_people(value: Any) -> list[str]:
    """Split a mixed technician field into stable names."""

    import re

    text = str(value or "").strip()
    if not text:
        return []
    return [part for part in (item.strip() for item in re.split(r"[、,，/；;\s]+", text)) if part]


def _meaningful_material_token(value: Any) -> str:
    """Return a normalized token for deciding whether material text is real.

    Some Jiandaoyun/Excel exports use placeholders such as ``.`` in the material
    code column when no spare was actually requested.  Those rows must not reach
    issue analysis or material matching, because later stages will otherwise try
    to match punctuation against real vehicle parts.
    """

    return re.sub(r"[^0-9a-zA-Z一-龥]+", "", str(value or "")).strip().lower()


def _is_valid_spare_row(*, spare_code: str, spare_name: str | None, quantity: int) -> bool:
    """Return whether one history material row can contribute spare evidence."""

    if quantity <= 0:
        return False
    return bool(_meaningful_material_token(spare_code) or _meaningful_material_token(spare_name))


def load_history_cases(inputs_dir: Path) -> list[dict[str, Any]]:
    """Load repair-history rows grouped by after-sales request id.

    简道云/Excel export uses one main row plus blank-id continuation rows for
    multi-line spare details.  Continuation rows inherit the most recent request
    id and only append material evidence, otherwise multi-material histories
    lose every spare after the first row.
    """

    path = inputs_dir / "维修历史记录.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True)["售后申请"]
    header = history_headers(sheet)
    grouped: dict[str, dict[str, Any]] = {}
    current_request_id = ""
    for row in sheet.iter_rows(min_row=3, values_only=True):
        raw_request_id = str(row[header["售后申请单号"]] or "").strip()
        request_id = raw_request_id or current_request_id
        if not request_id:
            continue
        if raw_request_id:
            current_request_id = raw_request_id
        spare_code = str(row[header["预定备件/维修件明细__备件物料编码"]] or "").strip()
        spare_name = str(row[header["预定备件/维修件明细__备件物料名称"]] or "").strip() or None
        quantity = safe_int(row[header["预定备件/维修件明细__申请数量"]], default=0)
        case = grouped.get(request_id)
        if case is None:
            case = {
                "request_id": request_id,
                "submission_type": str(row[header["提报类型"]] or "").strip() or None,
                "car_id": str(row[header["车辆识别码（车牌号）"]] or "").strip(),
                "mine_name": str(row[header["矿名"]] or "").strip() or None,
                "entity_id": str(row[header["车架号"]] or "").strip() or None,
                "car_type": str(row[header["车型"]] or "").strip() or None,
                "current_miles": safe_int(row[header["当前行驶里程"]], default=0),
                "service_suspension": bool_from_value(row[header["车辆是否停运"]]),
                "safety_issue": bool_from_value(row[header["是否涉及安全问题"]]),
                "description": str(row[header["故障描述"]] or "").strip(),
                "reporter": str(row[header["申报人"]] or "").strip() or None,
                "request_date": excelish_to_date_string(row[header["申报日期"]]),
                "importance_label": str(row[header["重要程度"]] or "").strip() or None,
                "issue_type": str(row[header["品质问题分类"]] or "").strip() or None,
                "fault_type": str(row[header["故障类型"]] or "").strip() or None,
                "repair_plan": str(row[header["维修方案"]] or "").strip() or None,
                "senior_required": bool_from_value(row[header["是否派遣大工"]]),
                "research_required": bool_from_value(row[header["是否需要研发出方案"]]),
                "maintenance_members": _split_people(row[header["派遣维修人员/大工"]]),
                "spares": {},
            }
            grouped[request_id] = case
        if _is_valid_spare_row(spare_code=spare_code, spare_name=spare_name, quantity=quantity):
            spare = case["spares"].setdefault(spare_name or spare_code, {"code": spare_code, "quantity": 0})
            spare["quantity"] += max(quantity, 0)
        case["maintenance_members"] = sorted(set(case["maintenance_members"]))
        if not case.get("current_miles"):
            case["current_miles"] = safe_int(row[header["当前行驶里程"]], default=0)
    return list(grouped.values())


def history_case_to_request_payload(case: dict[str, Any], *, default_phone: str = "13800009999") -> dict[str, Any]:
    """Build a frontend request payload from one grouped history case.

    The current mini-program submission API does not accept historical material
    rows directly; it accepts customer/request fields and lets the backend
    rediscover history and materials.  This helper therefore only projects the
    grouped case's request context into the frontend shape.  Multi-row spare
    evidence remains available on ``case["spares"]`` for assertions and audit
    metadata, but is intentionally not injected into the new request payload.
    """

    customer_name = str(case.get("mine_name") or case.get("reporter") or "历史案例客户").strip()
    problem_type = str(case.get("fault_type") or case.get("issue_type") or case.get("submission_type") or "矿车故障").strip()
    return {
        "customer_name": customer_name,
        "customer_phone": default_phone,
        "vehicle_plate": str(case.get("car_id") or "").strip(),
        # The workbook's mine name is the most stable location-like value
        # available in history rows.  It can match Delta's location workbook in
        # many cases and is still useful audit context when no exact distance
        # row exists.
        "location": str(case.get("mine_name") or "").strip() or customer_name,
        "problem_type": problem_type,
        "problem_desc": str(case.get("description") or "").strip(),
        "service_suspension": bool(case.get("service_suspension")),
    }


def build_request_payload_from_history_id(
    inputs_dir: Path,
    request_id: str,
    *,
    default_phone: str = "13800009999",
) -> dict[str, Any]:
    """Return a frontend request payload for one after-sales request id.

    Raises:
        ValueError: if the workbook does not contain the requested grouped case.
    """

    wanted = str(request_id).strip()
    for case in load_history_cases(inputs_dir):
        if str(case.get("request_id") or "").strip() == wanted:
            return history_case_to_request_payload(case, default_phone=default_phone)
    raise ValueError(f"History request id not found: {request_id}")
