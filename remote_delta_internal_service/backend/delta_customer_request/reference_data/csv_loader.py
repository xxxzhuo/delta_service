"""CSV-backed reference-data provider for normalized Delta data packages."""

from __future__ import annotations

import csv
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
from typing import Any

from delta_customer_request.core.vehicle_plate import normalize_vehicle_plate
from app.core.timezone import beijing_today

from .models import ReferenceDataSnapshot


def _read_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [{str(key or "").strip(): str(value or "").strip() for key, value in row.items()} for row in csv.DictReader(handle)]


def _find_file(data_dir: Path, suffix: str) -> Path:
    matches = sorted(data_dir.glob(f"*{suffix}.csv"))
    if not matches:
        raise FileNotFoundError(f"CSV reference data file not found: *{suffix}.csv in {data_dir}")
    return matches[0]


def _find_prefixed_file(data_dir: Path, prefix: str) -> Path:
    matches = sorted(data_dir.glob(f"{prefix}*.csv"))
    if not matches:
        raise FileNotFoundError(f"CSV reference data file not found: {prefix}*.csv in {data_dir}")
    return matches[0]


def _has_v2_package(data_dir: Path) -> bool:
    return all((list(data_dir.glob(f"{prefix}*.csv")) for prefix in ("06_", "07_", "08_", "10_", "12_", "13_", "14_", "15_")))


def _program_value(row: dict[str, str], field_name: str, default: Any = None) -> Any:
    marker = f"({field_name})"
    for key, value in row.items():
        if key == field_name or marker in key:
            text = str(value or "").strip()
            return text if text else default
    return default


def _v2_load_customers(data_dir: Path) -> dict[str, dict[str, Any]]:
    customers: dict[str, dict[str, Any]] = {}
    for row in _read_rows(_find_prefixed_file(data_dir, "07_")):
        name = str(_program_value(row, "customer_name", "") or "").strip()
        if not name:
            continue
        customers[name] = {
            "umbrella_group": _program_value(row, "umbrella_group"),
            "company_name": _program_value(row, "company_name"),
            "customer_name": name,
            "province": _program_value(row, "province"),
            "city": _program_value(row, "city"),
            "county": _program_value(row, "county"),
            "location": _program_value(row, "location", name),
            "warehouse": _program_value(row, "warehouse"),
            "distance_for_maintanence": _float_value(_program_value(row, "distance_for_maintanence")),
            "senior_maintenance": _program_value(row, "senior_maintenance"),
            "junior_maintenance": _program_value(row, "junior_maintenance"),
            "number_of_cars": _int_value(_program_value(row, "number_of_cars")),
        }
    return customers


def _v2_load_vehicles(data_dir: Path) -> dict[str, dict[str, Any]]:
    vehicles: dict[str, dict[str, Any]] = {}
    for row in _read_rows(_find_prefixed_file(data_dir, "06_")):
        key = normalize_vehicle_plate(_program_value(row, "car_id"))
        plate = normalize_vehicle_plate(_program_value(row, "vehicle_plate"))
        vin = normalize_vehicle_plate(_program_value(row, "entity_id"))
        key = normalize_vehicle_plate(_first(key, plate, vin))
        if not key:
            continue
        payload = {
            "car_id": key,
            "vehicle_plate": plate,
            "entity_id": vin or None,
            "car_type": str(_program_value(row, "car_type", "") or "").strip(),
            "customer_name": str(_program_value(row, "customer_name", "") or "").strip(),
            "source_customer_name": _program_value(row, "source_customer_name"),
            "date_manufacturing": _date_value(_program_value(row, "date_manufacturing")),
            "date_delivered": _date_value(_program_value(row, "date_delivered")),
            "date_warranty_expire": _date_value(_program_value(row, "date_warranty_expire")),
            "valid_warranty": _bool_value(_program_value(row, "valid_warranty")),
            "date_last_maintenance": _date_value(_program_value(row, "date_last_maintenance")),
            "current_miles": _int_value(_program_value(row, "current_miles")),
            "battery": _program_value(row, "battery"),
        }
        vehicles[key] = payload
        if plate and plate not in vehicles:
            vehicles[plate] = payload | {"car_id": plate}
        if vin and vin not in vehicles:
            vehicles[vin] = payload | {"car_id": vin}
    return vehicles


def _v2_load_history_cases(data_dir: Path) -> list[dict[str, Any]]:
    spares_by_request: dict[str, dict[str, dict[str, Any]]] = {}
    spares_path = _find_prefixed_file(data_dir, "09_")
    for row in _read_rows(spares_path):
        request_id = str(_program_value(row, "request_id", "") or "").strip()
        spare_name = str(_program_value(row, "spare_name", "") or "").strip()
        if not request_id or not spare_name:
            continue
        quantity = _float_value(_program_value(row, "quantity"), 0.0)
        if quantity <= 0:
            continue
        spares_by_request.setdefault(request_id, {})[spare_name] = {
            "code": _program_value(row, "spare_code"),
            "quantity": quantity,
        }

    cases: list[dict[str, Any]] = []
    for row in _read_rows(_find_prefixed_file(data_dir, "08_")):
        request_id = str(_program_value(row, "request_id", "") or "").strip()
        if not request_id:
            continue
        members = [
            item.strip()
            for item in str(_program_value(row, "maintenance_members", "") or "").replace("，", ",").replace("；", ",").split(",")
            if item.strip()
        ]
        cases.append(
            {
                "request_id": request_id,
                "submission_type": _program_value(row, "submission_type"),
                "car_id": str(_program_value(row, "car_id", "") or "").strip(),
                "mine_name": _program_value(row, "mine_name"),
                "entity_id": _program_value(row, "entity_id"),
                "car_type": _program_value(row, "car_type"),
                "current_miles": _int_value(_program_value(row, "current_miles")),
                "service_suspension": _bool_value(_program_value(row, "service_suspension")),
                "safety_issue": _bool_value(_program_value(row, "safety_issue")),
                "description": str(_program_value(row, "description", "") or "").strip(),
                "reporter": _program_value(row, "reporter"),
                "request_date": _date_value(_program_value(row, "request_date")),
                "importance_label": _program_value(row, "importance_label"),
                "issue_type": _program_value(row, "issue_type"),
                "fault_type": _program_value(row, "fault_type"),
                "repair_plan": _program_value(row, "repair_plan"),
                "senior_required": _bool_value(_program_value(row, "senior_required")),
                "research_required": _bool_value(_program_value(row, "research_required")),
                "maintenance_members": sorted(set(members)),
                "spares": spares_by_request.get(request_id, {}),
            }
        )
    return cases


def _v2_load_staff(data_dir: Path) -> tuple[dict[str, dict[str, bool]], dict[str, dict[str, Any]], dict[str, str]]:
    skills: dict[str, dict[str, bool]] = {}
    schedule: dict[str, dict[str, Any]] = {}
    userids: dict[str, str] = {}
    for row in _read_rows(_find_prefixed_file(data_dir, "10_")):
        name = str(_program_value(row, "engineer_name", "") or "").strip()
        if not name:
            continue
        skills[name] = {
            "机械": _bool_value(_program_value(row, "机械")),
            "电气": _bool_value(_program_value(row, "电气")),
            "强电": _bool_value(_program_value(row, "电气")),
            "液压": _bool_value(_program_value(row, "液压")),
            "软件": _bool_value(_program_value(row, "软件")),
        }
        if not any(skills[name].values()):
            skills[name] = _default_csv_skill_row()
        schedule[name] = {
            "available_date": _date_value(_program_value(row, "available_date")) or _default_available_date(),
            "last_task": str(_program_value(row, "last_task", "") or "").strip() or None,
        }
        userid = str(_program_value(row, "wecom_userid", "") or "").strip()
        if userid:
            userids[name] = userid
    return skills, schedule, userids


def _v2_load_materials(data_dir: Path) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    parts_catalog: dict[str, list[dict[str, Any]]] = {}
    material_codes: dict[str, dict[str, Any]] = {}
    pricing: dict[str, dict[str, Any]] = {}
    inventory: dict[str, dict[str, Any]] = {}

    for row in _read_rows(_find_prefixed_file(data_dir, "12_")):
        code = str(_program_value(row, "code", "") or "").strip()
        if not code:
            continue
        sheet = str(_program_value(row, "car_type", "") or "").strip() or "csv-v2"
        parts_catalog.setdefault(sheet, []).append(
            {
                "code": code,
                "name": _program_value(row, "name"),
                "quantity": _int_value(_program_value(row, "quantity")),
                "sheet": sheet,
            }
        )

    for row in _read_rows(_find_prefixed_file(data_dir, "13_")):
        old_code = str(_program_value(row, "old_code", "") or "").strip()
        new_code = str(_program_value(row, "new_code", "") or "").strip() or old_code
        if not old_code:
            continue
        payload = {
            "old_code": old_code,
            "description": _program_value(row, "description"),
            "new_code": new_code,
        }
        material_codes[old_code] = payload
        material_codes[new_code] = payload

    for row in _read_rows(_find_prefixed_file(data_dir, "14_")):
        code = str(_program_value(row, "material_code", "") or "").strip()
        warehouse = str(_program_value(row, "warehouse", "") or "").strip()
        if not code or not warehouse:
            continue
        inventory.setdefault(code, {"warehouses": {}})["warehouses"][warehouse] = {
            "safety_stock": _float_value(_program_value(row, "safety_stock")),
            "stock": _float_value(_program_value(row, "stock")),
        }

    for row in _read_rows(_find_prefixed_file(data_dir, "15_")):
        code = str(_program_value(row, "material_code", "") or "").strip()
        if not code:
            continue
        pricing[code] = {
            "new_name": _program_value(row, "new_name"),
            "material_name": _program_value(row, "material_name"),
            "car_type": _program_value(row, "car_type"),
            "subsystem": _program_value(row, "subsystem"),
            "category": _program_value(row, "category"),
            "quantity": _float_value(_program_value(row, "quantity")),
            "price_factor": _float_value(_program_value(row, "price_factor")),
            "unit_cost": _float_value(_program_value(row, "unit_cost")),
            "labor_cost": _float_value(_program_value(row, "labor_cost")),
            "unit_price": _float_value(_program_value(row, "unit_price")),
            "labor_price": _float_value(_program_value(row, "labor_price")),
            "total_price": _float_value(_program_value(row, "total_price")),
            "base_service_fee": _float_value(_program_value(row, "base_service_fee")),
            "distance_included_km": _float_value(_program_value(row, "distance_included_km")) or 100.0,
            "distance_extra_fee_per_km": _float_value(_program_value(row, "distance_extra_fee_per_km")) or 1.5,
        }

    return parts_catalog, material_codes, pricing, inventory


def _json_value(value: str, default: Any) -> Any:
    text = str(value or "").strip()
    if not text:
        return default
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return default


def _bool_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    return text in {"1", "true", "yes", "y", "on", "是", "需要", "启用"}


def _float_value(value: Any, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _int_value(value: Any, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _date_value(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if "T" in text:
        text = text.split("T", 1)[0]
    text = text.replace("/", "-").replace(".", "-")
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    return text


def _first(*values: Any) -> Any:
    for value in values:
        if str(value or "").strip():
            return value
    return None


def _load_customers(data_dir: Path) -> dict[str, dict[str, Any]]:
    customers: dict[str, dict[str, Any]] = {}
    for row in _read_rows(_find_file(data_dir, "客户矿点标准表")):
        raw = _json_value(row.get("原始JSON", ""), {})
        name = str(_first(raw.get("customer_name"), row.get("客户/矿点名称"), row.get("客户/矿点主键")) or "").strip()
        if not name:
            continue
        customers[name] = {
            "umbrella_group": _first(raw.get("umbrella_group"), row.get("所属集团")),
            "company_name": _first(raw.get("company_name"), row.get("所属矿务局/公司")),
            "customer_name": name,
            "province": _first(raw.get("province"), row.get("省")),
            "city": _first(raw.get("city"), row.get("市")),
            "county": _first(raw.get("county"), row.get("区县")),
            "location": _first(raw.get("location"), row.get("位置"), name),
            "warehouse": _first(raw.get("warehouse"), row.get("默认发货仓库")),
            "distance_for_maintanence": _float_value(_first(raw.get("distance_for_maintanence"), row.get("维修距离KM"))),
            "senior_maintenance": _first(raw.get("senior_maintenance"), row.get("大工责任人")),
            "junior_maintenance": _first(raw.get("junior_maintenance"), row.get("中工责任人")),
            "number_of_cars": _int_value(_first(raw.get("number_of_cars"), row.get("车辆台数"))),
        }
    return customers


def _load_vehicles(data_dir: Path) -> dict[str, dict[str, Any]]:
    vehicles: dict[str, dict[str, Any]] = {}
    for row in _read_rows(_find_file(data_dir, "车辆档案标准表")):
        raw = _json_value(row.get("原始JSON", ""), {})
        plate = normalize_vehicle_plate(_first(raw.get("vehicle_plate"), row.get("车辆识别码/车牌")))
        vin = normalize_vehicle_plate(_first(raw.get("entity_id"), row.get("车架号/VIN")))
        key = normalize_vehicle_plate(_first(raw.get("car_id"), row.get("车辆主键"), plate, vin))
        if not key:
            continue
        payload = {
            "car_id": key,
            "vehicle_plate": plate,
            "entity_id": vin or None,
            "car_type": str(_first(raw.get("car_type"), row.get("车型")) or "").strip(),
            "customer_name": str(_first(raw.get("customer_name"), row.get("客户名称")) or "").strip(),
            "date_manufacturing": _date_value(_first(raw.get("date_manufacturing"), row.get("出厂日期"))),
            "date_delivered": _date_value(_first(raw.get("date_delivered"), row.get("到矿验收日期"))),
            "date_warranty_expire": _date_value(_first(raw.get("date_warranty_expire"), row.get("质保到期日期"))),
            "valid_warranty": _bool_value(_first(raw.get("valid_warranty"), row.get("是否在保"))),
            "date_last_maintenance": _date_value(_first(raw.get("date_last_maintenance"), row.get("大修日期"))),
            "current_miles": _int_value(raw.get("current_miles")),
            "battery": _first(raw.get("battery"), row.get("备注")),
        }
        vehicles[key] = payload
        if plate and plate not in vehicles:
            vehicles[plate] = payload | {"car_id": plate}
        if vin and vin not in vehicles:
            vehicles[vin] = payload | {"car_id": vin}
    return vehicles


def _load_history_cases(data_dir: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for row in _read_rows(_find_file(data_dir, "历史案例标准表")):
        raw = _json_value(row.get("原始JSON", ""), {})
        request_id = str(_first(raw.get("request_id"), row.get("历史单号")) or "").strip()
        if not request_id:
            continue
        spares = _json_value(row.get("备件JSON", ""), raw.get("spares") or {})
        maintenance_members = raw.get("maintenance_members")
        if not isinstance(maintenance_members, list):
            maintenance_members = [item.strip() for item in str(row.get("维修人员") or "").replace("，", ",").split(",") if item.strip()]
        cases.append(
            {
                "request_id": request_id,
                "submission_type": _first(raw.get("submission_type"), row.get("提报类型")),
                "car_id": str(_first(raw.get("car_id"), row.get("车辆识别码/车牌")) or "").strip(),
                "mine_name": _first(raw.get("mine_name"), row.get("矿点/客户")),
                "entity_id": _first(raw.get("entity_id"), row.get("车架号/VIN")),
                "car_type": _first(raw.get("car_type"), row.get("车型")),
                "current_miles": _int_value(_first(raw.get("current_miles"), row.get("当前里程"))),
                "service_suspension": _bool_value(_first(raw.get("service_suspension"), row.get("是否停运"))),
                "safety_issue": _bool_value(_first(raw.get("safety_issue"), row.get("是否安全问题"))),
                "description": str(_first(raw.get("description"), row.get("故障描述")) or "").strip(),
                "reporter": _first(raw.get("reporter"), row.get("申报人")),
                "request_date": _date_value(_first(raw.get("request_date"), row.get("申报日期"))),
                "importance_label": _first(raw.get("importance_label"), row.get("重要程度")),
                "issue_type": _first(raw.get("issue_type"), row.get("问题分类")),
                "fault_type": _first(raw.get("fault_type"), row.get("故障类型")),
                "repair_plan": _first(raw.get("repair_plan"), row.get("真实维修方案")),
                "senior_required": _bool_value(_first(raw.get("senior_required"), row.get("是否派遣大工"))),
                "research_required": _bool_value(_first(raw.get("research_required"), row.get("是否需要研发"))),
                "maintenance_members": sorted(set(maintenance_members)),
                "spares": spares if isinstance(spares, dict) else {},
            }
        )
    return cases


def _load_staff(data_dir: Path) -> tuple[dict[str, dict[str, bool]], dict[str, dict[str, Any]], dict[str, str]]:
    skills: dict[str, dict[str, bool]] = {}
    schedule: dict[str, dict[str, Any]] = {}
    userids: dict[str, str] = {}
    for row in _read_rows(_find_file(data_dir, "大工能力与身份表")):
        name = str(row.get("大工姓名") or "").strip()
        if not name:
            continue
        # The normalized CSV package may temporarily lack complete skill
        # dimensions. Keep the recommendation flow alive and surface this as a
        # CSV data-quality warning instead of blocking at candidate lookup.
        skills[name] = _default_csv_skill_row()
        schedule[name] = {
            "available_date": _date_value(row.get("可用日期")) or _default_available_date(),
            "last_task": str(row.get("上次任务") or "").strip() or None,
        }
        userid = str(row.get("企业微信userid") or "").strip()
        if userid:
            userids[name] = userid
    return skills, schedule, userids


def _default_available_date() -> str:
    return (beijing_today() + timedelta(days=1)).isoformat()


def _default_csv_skill_row() -> dict[str, bool]:
    return {"机械": True, "电气": True, "强电": True, "液压": True, "软件": True}


def _augment_staff_from_history(
    *,
    history_cases: list[dict[str, Any]],
    senior_skills: dict[str, dict[str, bool]],
    staff_schedule: dict[str, dict[str, Any]],
) -> None:
    for case in history_cases:
        for raw_name in case.get("maintenance_members") or []:
            name = str(raw_name or "").strip()
            if not name:
                continue
            senior_skills.setdefault(name, _default_csv_skill_row())
            staff_schedule.setdefault(name, {"available_date": _default_available_date(), "last_task": case.get("mine_name")})


def _load_materials(data_dir: Path) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    parts_catalog: dict[str, list[dict[str, Any]]] = {}
    material_codes: dict[str, dict[str, Any]] = {}
    pricing: dict[str, dict[str, Any]] = {}
    inventory: dict[str, dict[str, Any]] = {}
    for row in _read_rows(_find_file(data_dir, "物料标准表")):
        code = str(row.get("物料编码") or "").strip()
        if not code:
            continue
        new_code = str(row.get("最新通用编码") or "").strip() or code
        name = str(row.get("物料名称") or "").strip() or None
        car_type = str(row.get("适用车型") or "").strip() or None
        sheet = str(row.get("来源车型Sheet") or "").strip() or car_type or "csv"
        quantity = _int_value(row.get("车用数量"))
        parts_catalog.setdefault(sheet, []).append({"code": code, "name": name, "quantity": quantity, "sheet": sheet})
        mapping = _json_value(row.get("编码映射JSON", ""), {})
        payload = {
            "old_code": str(mapping.get("old_code") or code),
            "description": mapping.get("description") or name,
            "new_code": str(mapping.get("new_code") or new_code),
        }
        material_codes[code] = payload
        material_codes[new_code] = payload
        price = _json_value(row.get("报价JSON", ""), {})
        if isinstance(price, dict) and (price or new_code):
            pricing[new_code] = {
                "new_name": price.get("new_name") or name,
                "car_type": price.get("car_type") or car_type,
                "subsystem": price.get("subsystem"),
                "unit_cost": _float_value(price.get("unit_cost")),
                "labor_cost": _float_value(price.get("labor_cost")),
                "unit_price": _float_value(price.get("unit_price")),
                "labor_price": _float_value(price.get("labor_price")),
                "total_price": _float_value(price.get("total_price")),
            }
        stock = _json_value(row.get("库存JSON", ""), {})
        if isinstance(stock, dict) and stock:
            inventory[code] = stock
    return parts_catalog, material_codes, pricing, inventory


def _csv_snapshot_id(data_dir: Path) -> str:
    digest = hashlib.sha1()
    for path in sorted(data_dir.glob("*.csv")):
        stat = path.stat()
        digest.update(path.name.encode("utf-8"))
        digest.update(str(stat.st_size).encode("ascii"))
        digest.update(str(stat.st_mtime_ns).encode("ascii"))
    return f"csv:{data_dir}:{digest.hexdigest()[:12]}"


class CsvReferenceDataProvider:
    """Load normalized CSV exports into the runtime reference snapshot shape."""

    def __init__(self, data_dir: Path, *, snapshot_id: str | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.snapshot_id = snapshot_id

    def current_snapshot(self) -> ReferenceDataSnapshot:
        if _has_v2_package(self.data_dir):
            senior_skills, staff_schedule, engineer_userids = _v2_load_staff(self.data_dir)
            parts_catalog, material_codes, pricing, inventory = _v2_load_materials(self.data_dir)
            history_cases = _v2_load_history_cases(self.data_dir)
            vehicles = _v2_load_vehicles(self.data_dir)
            customers = _v2_load_customers(self.data_dir)
            source_name = "csv-v2"
            validation_warnings = ["distance_matrix not provided by normalized CSV V2 package"]
        else:
            senior_skills, staff_schedule, engineer_userids = _load_staff(self.data_dir)
            parts_catalog, material_codes, pricing, inventory = _load_materials(self.data_dir)
            history_cases = _load_history_cases(self.data_dir)
            vehicles = _load_vehicles(self.data_dir)
            customers = _load_customers(self.data_dir)
            source_name = "csv"
            validation_warnings = [
                "distance_matrix not provided by normalized CSV package",
                "csv senior skill/schedule data is temporarily lenient; verify engineer assignment manually",
            ]
        _augment_staff_from_history(
            history_cases=history_cases,
            senior_skills=senior_skills,
            staff_schedule=staff_schedule,
        )
        sources = {
            "vehicles": vehicles,
            "customers": customers,
            "parts_catalog": parts_catalog,
            "material_codes": material_codes,
            "pricing": pricing,
            "inventory": inventory,
            "distance_matrix": {},
            "senior_skills": senior_skills,
            "staff_schedule": staff_schedule,
            "history_cases": history_cases,
        }
        return ReferenceDataSnapshot.from_sources(
            sources=sources,
            snapshot_id=self.snapshot_id or _csv_snapshot_id(self.data_dir),
            source=source_name,
            engineer_userids=engineer_userids,
            validation_warnings=validation_warnings,
        )
