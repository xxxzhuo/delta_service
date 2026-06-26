"""Jiandaoyun-backed reference-data provider.

The Jiandaoyun forms are treated as the source of truth. Some logical tables
required by the Delta processor, such as vehicles, customers, and schedules, may
not exist as complete standalone forms in Jiandaoyun. This provider therefore
loads the real operational forms first and derives missing logical reference
tables from after-sales requests and task records.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
import json
from pathlib import Path
import re
from typing import Any, Mapping

from jdy_client import JdyClient, JdyCredentials

from app.core.timezone import beijing_now, beijing_today
from delta_customer_request.core.material.car_spares_cache import resolve_parts_sheet_name
from delta_customer_request.core.vehicle_plate import normalize_vehicle_plate

from .models import ReferenceDataSnapshot


ISSUE_TYPES = ("机械", "电气", "液压", "软件")


def _utc_now_iso() -> str:
    return beijing_now().replace(microsecond=0).isoformat()


def _unwrap(value: Any) -> Any:
    """Return a plain value from common Jiandaoyun widget payload shapes."""

    if isinstance(value, dict):
        if "value" in value:
            return _unwrap(value["value"])
        if "name" in value:
            return value.get("name")
    return value


def _text(value: Any) -> str:
    value = _unwrap(value)
    if value is None:
        return ""
    if isinstance(value, list):
        return "、".join(str(_unwrap(item)).strip() for item in value if str(_unwrap(item)).strip())
    if isinstance(value, dict):
        address_parts = [
            str(value.get(key) or "").strip()
            for key in ("province", "city", "district", "detail")
            if str(value.get(key) or "").strip()
        ]
        if address_parts:
            return "-".join(address_parts)
    return str(value).strip()


def _float(value: Any, default: float = 0.0) -> float:
    text = _text(value)
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(_float(value, default=float(default)))
    except (TypeError, ValueError):
        return default


def _bool(value: Any) -> bool:
    text = _text(value).lower()
    return text in {"true", "1", "yes", "y", "是", "需要", "✓", "on"}


def _split_people(value: Any) -> list[str]:
    return [part for part in re.split(r"[、，,;\s]+", _text(value)) if part]


def _user_name(value: Any) -> str:
    if isinstance(value, Mapping):
        return _text(value.get("name"))
    return _text(value)


def _user_id(value: Any) -> str:
    if isinstance(value, Mapping):
        return _text(value.get("username") or value.get("integrate_id") or value.get("userid"))
    return ""


def _append_person(target: dict[str, str], value: Any) -> None:
    if isinstance(value, list):
        for item in value:
            _append_person(target, item)
        return
    name = _user_name(value)
    userid = _user_id(value)
    if name and userid:
        target.setdefault(name, userid)


def _is_inactive_user(value: Mapping[str, Any]) -> bool:
    username = _text(value.get("username") or value.get("integrate_id") or value.get("userid"))
    status = _text(value.get("status"))
    return username.startswith("#") or (bool(status) and status != "1")


def _collect_inactive_user_names(value: Any, target: set[str]) -> None:
    if isinstance(value, Mapping):
        name = _user_name(value)
        if name and _is_inactive_user(value):
            target.add(name)
        for item in value.values():
            _collect_inactive_user_names(item, target)
    elif isinstance(value, list):
        for item in value:
            _collect_inactive_user_names(item, target)


def _engineer_allowed(name: str, active_names: set[str] | None, inactive_names: set[str]) -> bool:
    if not name or name in inactive_names:
        return False
    return active_names is None or name in active_names


def _default_skill_row() -> dict[str, bool]:
    return {issue_type: True for issue_type in ISSUE_TYPES}


class JiandaoyunReferenceDataProvider:
    """Load reference data from Jiandaoyun Open API with latest-cache fallback."""

    REQUIRED_FORMS = {
        "history_cases",
        "parts_catalog",
        "material_codes",
        "pricing",
        "inventory",
    }
    REQUIRED_FIELD_MAP = {
        "history_cases": {"request_id", "vehicle_plate", "problem_desc"},
        "parts_catalog": {"car_type", "code"},
        "material_codes": {"old_code", "new_code"},
        "pricing": {"new_code"},
        "inventory": {"code"},
    }
    OPTIONAL_FIELD_MAP = {
        "vehicles": {"vehicle_plate", "car_type", "customer_name"},
        "customers": {"customer_name"},
        "distance_matrix": {"origin", "destination", "distance"},
        "senior_skills": {"engineer_name"},
        "staff_schedule": {"engineer_name"},
        "history_spares": {"spare_code", "quantity"},
        "mine_engineers": {"mine_name", "engineer_name"},
    }

    def __init__(
        self,
        *,
        api_key: str,
        app_id: str,
        forms: Mapping[str, str],
        field_map: Mapping[str, Mapping[str, str]],
        host: str = "https://api.jiandaoyun.com/api",
        cache_path: str | Path = "/tmp/repair-mvp/jdy-reference-cache/latest.json",
        page_size: int = 100,
        strict_validation: bool = False,
    ) -> None:
        self.api_key = api_key
        self.app_id = app_id
        self.forms = dict(forms)
        self.field_map = {key: dict(value) for key, value in field_map.items()}
        self.host = host
        self.cache_path = Path(cache_path)
        self.page_size = page_size
        self.strict_validation = strict_validation

    def current_snapshot(self) -> ReferenceDataSnapshot:
        """Fetch, map, validate, cache, and return the current snapshot."""

        try:
            snapshot = self._fetch_snapshot()
            self._write_cache(snapshot)
            return snapshot
        except Exception:
            cached = self._read_cache()
            if cached is not None:
                return cached
            raise

    def _fetch_snapshot(self) -> ReferenceDataSnapshot:
        missing_forms = sorted(self.REQUIRED_FORMS - set(k for k, v in self.forms.items() if v))
        if missing_forms:
            raise RuntimeError(f"missing Jiandaoyun forms: {', '.join(missing_forms)}")
        missing_fields = self._missing_required_field_map()
        if missing_fields:
            raise RuntimeError(f"missing Jiandaoyun field mappings: {', '.join(missing_fields)}")
        if not self.api_key.strip():
            raise RuntimeError("missing JDY_API_KEY")
        if not self.app_id.strip():
            raise RuntimeError("missing JDY_APP_ID")

        credentials = JdyCredentials(api_key=self.api_key, host=self.host)
        raw: dict[str, list[dict[str, Any]]] = {}
        with JdyClient(credentials) as client:
            for name, entry_id in self.forms.items():
                if not entry_id:
                    continue
                raw[name] = list(
                    client.iter_records(
                        self.app_id,
                        entry_id,
                        page_size=self.page_size,
                    )
                )

        sources = self._map_sources(raw)
        warnings = self._validate_sources(sources)
        if warnings and self.strict_validation:
            raise RuntimeError("Jiandaoyun reference-data validation failed: " + "; ".join(warnings[:10]))

        snapshot_id = f"jiandaoyun:{self.app_id}:{_utc_now_iso()}"
        return ReferenceDataSnapshot.from_sources(
            sources=sources,
            snapshot_id=snapshot_id,
            source="jiandaoyun",
            engineer_userids=sources.get("engineer_userids", {}),
            validation_warnings=warnings,
        )

    def _map_sources(self, raw: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
        engineer_userids, active_engineers, inactive_engineers = self._map_engineer_directory(raw.get("engineer_users", []))
        inactive_engineers.update(self._discover_inactive_engineers(raw))
        for name, userid in self._discover_engineer_userids(raw).items():
            if not _engineer_allowed(name, active_engineers, inactive_engineers):
                continue
            engineer_userids.setdefault(name, userid)

        history_cases = self._map_history_cases(raw.get("history_cases", []), raw.get("history_spares", []))
        task_cases = self._map_task_cases(raw.get("tasks", []))

        vehicles = self._map_vehicles(raw.get("vehicles", []))
        customers = self._map_customers(raw.get("customers", []))
        derived = self._derive_from_cases([*history_cases, *task_cases], engineer_userids, active_engineers, inactive_engineers)
        vehicles.update({key: value for key, value in derived["vehicles"].items() if key not in vehicles})
        customers.update({key: value for key, value in derived["customers"].items() if key not in customers})
        mine_engineers = self._map_mine_engineers(raw.get("mine_engineers", []), active_engineers, inactive_engineers)
        self._apply_mine_engineers(customers, mine_engineers)
        self._reconcile_vehicle_customers(vehicles, customers)

        senior_skills = self._map_senior_skills(raw.get("senior_skills", []), active_engineers, inactive_engineers)
        staff_schedule = self._map_staff_schedule(raw.get("staff_schedule", []), engineer_userids, active_engineers, inactive_engineers)
        for name, skills in derived["senior_skills"].items():
            senior_skills.setdefault(name, skills)
        for name, schedule in derived["staff_schedule"].items():
            staff_schedule.setdefault(name, schedule)
        available_date = (beijing_today() + timedelta(days=1)).isoformat()
        for name in sorted(set(mine_engineers.values())):
            if not name:
                continue
            senior_skills.setdefault(name, _default_skill_row())
            staff_schedule.setdefault(
                name,
                {
                    "available_date": available_date,
                    "last_task": None,
                    "wecom_userid": engineer_userids.get(name, ""),
                },
            )

        return {
            "vehicles": vehicles,
            "customers": customers,
            "parts_catalog": self._map_parts_catalog(raw.get("parts_catalog", [])),
            "material_codes": self._map_material_codes(raw.get("material_codes", [])),
            "pricing": self._map_pricing(raw.get("pricing", [])),
            "inventory": self._map_inventory(raw.get("inventory", [])),
            "distance_matrix": self._map_distance_matrix(raw.get("distance_matrix", [])),
            "senior_skills": senior_skills,
            "staff_schedule": staff_schedule,
            "history_cases": history_cases,
            "engineer_userids": engineer_userids,
        }

    def _field(self, record: Mapping[str, Any], group: str, *names: str) -> Any:
        mapping = self.field_map.get(group, {})
        for name in names:
            field_id = mapping.get(name)
            if field_id and field_id in record:
                return record[field_id]
            if name in record:
                return record[name]
        return ""

    def _subfield(self, record: Mapping[str, Any], group: str, *names: str) -> Any:
        return _unwrap(self._field(record, group, *names))

    def _map_vehicles(self, records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        vehicles: dict[str, dict[str, Any]] = {}
        for record in records:
            plate = normalize_vehicle_plate(self._subfield(record, "vehicles", "vehicle_plate", "plate", "car_id"))
            vin = normalize_vehicle_plate(self._subfield(record, "vehicles", "vin", "entity_id"))
            primary_key = plate or vin
            if not primary_key:
                continue
            payload = {
                "car_id": primary_key,
                "vehicle_plate": plate,
                "entity_id": vin,
                "car_type": _text(self._subfield(record, "vehicles", "car_type", "model")),
                "customer_name": _text(self._subfield(record, "vehicles", "customer_name")),
                "date_manufacturing": _text(self._subfield(record, "vehicles", "date_manufacturing")),
                "date_delivered": _text(self._subfield(record, "vehicles", "date_delivered")),
                "date_warranty_expire": _text(self._subfield(record, "vehicles", "date_warranty_expire")),
                "valid_warranty": _bool(self._subfield(record, "vehicles", "valid_warranty")),
                "date_last_maintenance": _text(self._subfield(record, "vehicles", "date_last_maintenance")),
                "current_miles": _int(self._subfield(record, "vehicles", "current_miles")),
                "battery": _text(self._subfield(record, "vehicles", "battery", "remark")) or None,
            }
            vehicles[primary_key] = payload
            if plate and vin and vin not in vehicles:
                vehicles[vin] = payload | {"car_id": vin, "vehicle_plate": plate, "entity_id": vin}
        return vehicles

    def _map_customers(self, records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        customers: dict[str, dict[str, Any]] = {}
        for record in records:
            name = _text(self._subfield(record, "customers", "customer_name"))
            if not name:
                continue
            province = _text(self._subfield(record, "customers", "province"))
            city = _text(self._subfield(record, "customers", "city"))
            county = _text(self._subfield(record, "customers", "county"))
            customers[name] = {
                "umbrella_group": _text(self._subfield(record, "customers", "umbrella_group")) or None,
                "company_name": _text(self._subfield(record, "customers", "company_name")) or None,
                "customer_name": name,
                "province": province or None,
                "city": city or None,
                "county": county or None,
                "location": "-".join(part for part in (province, city, county) if part),
                "warehouse": _text(self._subfield(record, "customers", "warehouse")) or None,
                "distance_for_maintanence": _float(
                    self._subfield(record, "customers", "distance_for_maintanence", "maintenance_distance")
                ),
                "senior_maintenance": _text(self._subfield(record, "customers", "senior_maintenance")) or None,
                "junior_maintenance": _text(self._subfield(record, "customers", "junior_maintenance")) or None,
                "number_of_cars": _int(self._subfield(record, "customers", "number_of_cars")),
            }
        return customers

    def _map_parts_catalog(self, records: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
        catalog: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            car_type = _text(self._subfield(record, "parts_catalog", "car_type", "model"))
            code = _text(self._subfield(record, "parts_catalog", "code", "material_code"))
            if not car_type or not code:
                continue
            catalog.setdefault(car_type, []).append(
                {
                    "code": code,
                    "name": _text(self._subfield(record, "parts_catalog", "name", "material_name")) or None,
                    "quantity": _int(self._subfield(record, "parts_catalog", "quantity")),
                    "sheet": car_type,
                }
            )
        return catalog

    def _map_material_codes(self, records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        mapping: dict[str, dict[str, Any]] = {}
        for record in records:
            old_code = _text(self._subfield(record, "material_codes", "old_code", "material_code"))
            if not old_code:
                continue
            new_code = _text(self._subfield(record, "material_codes", "new_code", "latest_code")) or old_code
            payload = {
                "old_code": old_code,
                "description": _text(self._subfield(record, "material_codes", "description")) or None,
                "new_code": new_code,
            }
            mapping[old_code] = payload
            mapping[new_code] = payload
        return mapping

    def _map_pricing(self, records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        pricing: dict[str, dict[str, Any]] = {}
        for record in records:
            code = _text(self._subfield(record, "pricing", "new_code", "code"))
            if not code:
                continue
            pricing[code] = {
                "new_name": _text(self._subfield(record, "pricing", "new_name", "name")) or None,
                "material_name": _text(self._subfield(record, "pricing", "name", "material_name")) or None,
                "car_type": _text(self._subfield(record, "pricing", "car_type")) or None,
                "subsystem": _text(self._subfield(record, "pricing", "subsystem")) or None,
                "category": _text(self._subfield(record, "pricing", "category")) or None,
                "quantity": _float(self._subfield(record, "pricing", "quantity")),
                "price_factor": _float(self._subfield(record, "pricing", "price_factor")),
                "unit_cost": _float(self._subfield(record, "pricing", "unit_cost")),
                "labor_cost": _float(self._subfield(record, "pricing", "labor_cost")),
                "unit_price": _float(self._subfield(record, "pricing", "unit_price")),
                "labor_price": _float(self._subfield(record, "pricing", "labor_price")),
                "total_price": _float(self._subfield(record, "pricing", "total_price")),
            }
        return pricing

    def _map_inventory(self, records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        inventory: dict[str, dict[str, Any]] = {}
        for record in records:
            code = _text(self._subfield(record, "inventory", "code", "material_code"))
            if not code:
                continue
            inventory[code] = {
                "model": _text(self._subfield(record, "inventory", "model", "car_type")) or None,
                "warehouses": {
                    "深圳仓": {
                        "safety_stock": _float(self._subfield(record, "inventory", "shenzhen_safety_stock")),
                        "stock": _float(self._subfield(record, "inventory", "shenzhen_stock")),
                    },
                    "大柳塔仓": {
                        "safety_stock": _float(self._subfield(record, "inventory", "daliuta_safety_stock")),
                        "stock": _float(self._subfield(record, "inventory", "daliuta_stock")),
                    },
                    "宁煤仓": {
                        "safety_stock": _float(self._subfield(record, "inventory", "ningmei_safety_stock")),
                        "stock": _float(self._subfield(record, "inventory", "ningmei_stock")),
                    },
                },
            }
        return inventory

    def _map_distance_matrix(self, records: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
        matrix: dict[str, dict[str, float]] = {}
        for record in records:
            origin = _text(self._subfield(record, "distance_matrix", "origin"))
            destination = _text(self._subfield(record, "distance_matrix", "destination", "dest"))
            if not origin or not destination:
                continue
            matrix.setdefault(origin, {})[destination] = _float(self._subfield(record, "distance_matrix", "distance"))
        return matrix

    def _map_senior_skills(
        self,
        records: list[dict[str, Any]],
        active_engineers: set[str] | None,
        inactive_engineers: set[str],
    ) -> dict[str, dict[str, bool]]:
        skills: dict[str, dict[str, bool]] = {}
        for record in records:
            name = _text(self._subfield(record, "senior_skills", "engineer_name", "name"))
            if not _engineer_allowed(name, active_engineers, inactive_engineers):
                continue
            explicit = {
                "机械": self._skill_enabled(self._subfield(record, "senior_skills", "mechanical")),
                "电气": self._skill_enabled(self._subfield(record, "senior_skills", "electrical")),
                "液压": self._skill_enabled(self._subfield(record, "senior_skills", "hydraulic")),
                "软件": self._skill_enabled(self._subfield(record, "senior_skills", "software")),
            }
            skills[name] = explicit if any(explicit.values()) else _default_skill_row()
        return skills

    @staticmethod
    def _skill_enabled(value: Any) -> bool:
        text = _text(value)
        return bool(text) and text.upper() != "X"

    def _map_staff_schedule(
        self,
        records: list[dict[str, Any]],
        engineer_userids: dict[str, str],
        active_engineers: set[str] | None,
        inactive_engineers: set[str],
    ) -> dict[str, dict[str, Any]]:
        schedule: dict[str, dict[str, Any]] = {}
        for record in records:
            name = _text(self._subfield(record, "staff_schedule", "engineer_name", "name"))
            if not _engineer_allowed(name, active_engineers, inactive_engineers):
                continue
            schedule[name] = {
                "available_date": _text(self._subfield(record, "staff_schedule", "available_date")) or None,
                "last_task": _text(self._subfield(record, "staff_schedule", "last_task")) or None,
                "wecom_userid": engineer_userids.get(name, ""),
            }
        return schedule

    def _map_engineer_directory(self, records: list[dict[str, Any]]) -> tuple[dict[str, str], set[str] | None, set[str]]:
        userids: dict[str, str] = {}
        active_names: set[str] | None = set() if records else None
        inactive_names: set[str] = set()
        for record in records:
            name = _text(self._subfield(record, "engineer_users", "engineer_name", "name"))
            if not name:
                continue
            enabled_value = self._subfield(record, "engineer_users", "enabled")
            if _text(enabled_value) and not _bool(enabled_value):
                inactive_names.add(name)
                continue
            if active_names is not None:
                active_names.add(name)
            userid = _text(self._subfield(record, "engineer_users", "wecom_userid", "userid"))
            if name and userid:
                userids[name] = userid
        return userids, active_names, inactive_names

    def _discover_engineer_userids(self, raw: Mapping[str, list[dict[str, Any]]]) -> dict[str, str]:
        userids: dict[str, str] = {}
        for record in raw.get("history_cases", []):
            for field_name in ("maintenance_members", "reporter", "creator", "assignee"):
                _append_person(userids, self._field(record, "history_cases", field_name))
        for record in raw.get("tasks", []):
            for field_name in ("engineer_name", "assignee", "reporter"):
                _append_person(userids, self._field(record, "tasks", field_name))
            for value in record.values():
                _append_person(userids, value)
        for record in raw.get("senior_skills", []):
            _append_person(userids, self._field(record, "senior_skills", "engineer_name", "name"))
        for record in raw.get("mine_engineers", []):
            _append_person(userids, self._field(record, "mine_engineers", "engineer_name", "name"))
        return userids

    def _discover_inactive_engineers(self, raw: Mapping[str, list[dict[str, Any]]]) -> set[str]:
        inactive: set[str] = set()
        for records in raw.values():
            for record in records:
                _collect_inactive_user_names(record, inactive)
        return inactive

    def _map_mine_engineers(
        self,
        records: list[dict[str, Any]],
        active_engineers: set[str] | None,
        inactive_engineers: set[str],
    ) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for record in records:
            mine_name = _text(self._subfield(record, "mine_engineers", "mine_name", "customer_name"))
            engineer_name = _text(self._subfield(record, "mine_engineers", "engineer_name", "name"))
            if mine_name and _engineer_allowed(engineer_name, active_engineers, inactive_engineers):
                mapping[mine_name] = engineer_name
        return mapping

    @staticmethod
    def _normalize_mine_name(value: str) -> str:
        normalized = re.sub(r"[\s·.\-_（）()]+", "", value or "")
        replacements = (
            "国家能源集团",
            "中国神华能源股份有限公司",
            "陕西陕煤",
            "陕煤集团",
            "陕西延长石油",
            "内蒙古汇能煤电集团",
            "鄂尔多斯市",
            "神木县",
            "神木市",
            "榆林市",
            "山西",
            "集团有限责任公司",
            "有限责任公司",
            "股份有限公司",
            "有限公司",
            "矿业",
            "煤业",
            "能源",
            "煤矿",
            "公司",
        )
        previous = None
        while previous != normalized:
            previous = normalized
            for token in replacements:
                normalized = normalized.replace(token, "")
        return normalized

    def _match_mine_engineer(self, customer_name: str, mine_engineers: Mapping[str, str]) -> str:
        normalized_customer = self._normalize_mine_name(customer_name)
        if not normalized_customer:
            return ""
        normalized_map = {
            self._normalize_mine_name(mine): engineer
            for mine, engineer in mine_engineers.items()
            if self._normalize_mine_name(mine) and engineer
        }
        if normalized_customer in normalized_map:
            return normalized_map[normalized_customer]
        for mine, engineer in normalized_map.items():
            if mine in normalized_customer or normalized_customer in mine:
                return engineer
        return ""

    def _apply_mine_engineers(self, customers: dict[str, dict[str, Any]], mine_engineers: Mapping[str, str]) -> None:
        for mine_name, engineer_name in mine_engineers.items():
            customers.setdefault(
                mine_name,
                {
                    "umbrella_group": None,
                    "company_name": None,
                    "customer_name": mine_name,
                    "province": None,
                    "city": None,
                    "county": None,
                    "location": mine_name,
                    "warehouse": "深圳仓",
                    "distance_for_maintanence": 0.0,
                    "senior_maintenance": None,
                    "junior_maintenance": None,
                    "number_of_cars": 0,
                },
            )
            customers[mine_name]["senior_maintenance"] = engineer_name
            customers[mine_name]["senior_maintenance_source"] = "mine_engineers"
        for customer_name, payload in customers.items():
            engineer_name = self._match_mine_engineer(customer_name, mine_engineers)
            if engineer_name:
                payload["senior_maintenance"] = engineer_name
                payload["senior_maintenance_source"] = "mine_engineers"

    def _reconcile_vehicle_customers(self, vehicles: dict[str, dict[str, Any]], customers: Mapping[str, dict[str, Any]]) -> None:
        normalized_customers = [
            (self._normalize_mine_name(customer_name), customer_name)
            for customer_name in customers
            if self._normalize_mine_name(customer_name)
        ]
        normalized_customers.sort(key=lambda item: len(item[0]), reverse=True)
        for row in vehicles.values():
            customer_name = _text(row.get("customer_name"))
            if not customer_name or customer_name in customers:
                continue
            normalized = self._normalize_mine_name(customer_name)
            if not normalized:
                continue
            for normalized_customer, canonical_name in normalized_customers:
                if normalized_customer in normalized or normalized in normalized_customer:
                    row["source_customer_name"] = customer_name
                    row["customer_name"] = canonical_name
                    break

    def _map_task_cases(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cases: list[dict[str, Any]] = []
        for record in records:
            request_id = _text(self._subfield(record, "tasks", "request_id"))
            if not request_id:
                continue
            cases.append(
                {
                    "request_id": request_id,
                    "car_id": normalize_vehicle_plate(self._subfield(record, "tasks", "vehicle_plate", "car_id")),
                    "mine_name": _text(self._subfield(record, "tasks", "customer_name", "mine_name")) or None,
                    "entity_id": _text(self._subfield(record, "tasks", "entity_id", "vin")) or None,
                    "car_type": _text(self._subfield(record, "tasks", "car_type")) or None,
                    "description": _text(self._subfield(record, "tasks", "problem_desc", "description")),
                    "request_date": _text(self._subfield(record, "tasks", "request_date")),
                    "issue_type": _text(self._subfield(record, "tasks", "issue_type")) or None,
                    "repair_plan": _text(self._subfield(record, "tasks", "repair_plan")) or None,
                    "maintenance_members": _split_people(self._subfield(record, "tasks", "maintenance_members", "engineer_name")),
                    "spares": {},
                }
            )
        return cases

    def _derive_from_cases(
        self,
        cases: list[dict[str, Any]],
        engineer_userids: dict[str, str],
        active_engineers: set[str] | None,
        inactive_engineers: set[str],
    ) -> dict[str, Any]:
        vehicles: dict[str, dict[str, Any]] = {}
        customers: dict[str, dict[str, Any]] = {}
        member_counts_by_customer: dict[str, dict[str, int]] = {}
        last_task_by_member: dict[str, str] = {}
        for case in cases:
            plate = normalize_vehicle_plate(case.get("car_id"))
            customer = _text(case.get("mine_name"))
            if plate and plate not in vehicles:
                vehicles[plate] = {
                    "car_id": plate,
                    "entity_id": _text(case.get("entity_id")),
                    "car_type": _text(case.get("car_type")),
                    "customer_name": customer,
                    "date_manufacturing": "",
                    "date_delivered": "",
                    "date_warranty_expire": "",
                    "valid_warranty": False,
                    "date_last_maintenance": "",
                    "current_miles": _int(case.get("current_miles")),
                    "battery": None,
                }
            if customer:
                customers.setdefault(
                    customer,
                    {
                        "umbrella_group": None,
                        "company_name": None,
                        "customer_name": customer,
                        "province": None,
                        "city": None,
                        "county": None,
                        "location": customer,
                        "warehouse": "深圳仓",
                        "distance_for_maintanence": 0.0,
                        "senior_maintenance": None,
                        "junior_maintenance": None,
                        "number_of_cars": 0,
                    },
                )
            for member in case.get("maintenance_members") or []:
                name = _text(member)
                if not _engineer_allowed(name, active_engineers, inactive_engineers):
                    continue
                if customer:
                    member_counts_by_customer.setdefault(customer, {})
                    member_counts_by_customer[customer][name] = member_counts_by_customer[customer].get(name, 0) + 1
                    last_task_by_member[name] = customer
        for customer, counts in member_counts_by_customer.items():
            if customer in customers and counts:
                customers[customer]["senior_maintenance"] = max(counts.items(), key=lambda item: item[1])[0]
        people = set(engineer_userids) | set(last_task_by_member)
        for case in cases:
            people.update(
                name
                for name in (_text(member) for member in (case.get("maintenance_members") or []))
                if _engineer_allowed(name, active_engineers, inactive_engineers)
            )
        available_date = (beijing_today() + timedelta(days=1)).isoformat()
        return {
            "vehicles": vehicles,
            "customers": customers,
            "senior_skills": {name: _default_skill_row() for name in sorted(people)},
            "staff_schedule": {
                name: {
                    "available_date": available_date,
                    "last_task": last_task_by_member.get(name),
                    "wecom_userid": engineer_userids.get(name, ""),
                }
                for name in sorted(people)
            },
        }

    def _map_history_cases(self, records: list[dict[str, Any]], spare_records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        spares_by_request: dict[str, dict[str, dict[str, Any]]] = {}
        for record in spare_records:
            request_id = _text(self._subfield(record, "history_spares", "request_id"))
            code = _text(self._subfield(record, "history_spares", "spare_code", "code"))
            name = _text(self._subfield(record, "history_spares", "spare_name", "name")) or code
            quantity = _int(self._subfield(record, "history_spares", "quantity"), default=1)
            if request_id and (code or name) and quantity > 0:
                spares_by_request.setdefault(request_id, {})[name] = {"code": code, "quantity": quantity}

        cases: list[dict[str, Any]] = []
        for record in records:
            request_id = _text(self._subfield(record, "history_cases", "request_id"))
            if not request_id:
                continue
            spares = dict(spares_by_request.get(request_id, {}))
            embedded_spares = _unwrap(self._field(record, "history_cases", "spares"))
            if isinstance(embedded_spares, list):
                for item in embedded_spares:
                    if not isinstance(item, Mapping):
                        continue
                    code = _text(self._subfield(item, "history_spares", "spare_code", "code"))
                    name = _text(self._subfield(item, "history_spares", "spare_name", "name")) or code
                    quantity = _int(self._subfield(item, "history_spares", "quantity"), default=1)
                    if (code or name) and quantity > 0:
                        spares[name] = {"code": code, "quantity": quantity}
            cases.append(
                {
                    "request_id": request_id,
                    "submission_type": _text(self._subfield(record, "history_cases", "submission_type")) or None,
                    "car_id": normalize_vehicle_plate(self._subfield(record, "history_cases", "vehicle_plate", "car_id")),
                    "mine_name": _text(self._subfield(record, "history_cases", "mine_name", "customer_name")) or None,
                    "entity_id": _text(self._subfield(record, "history_cases", "entity_id", "vin")) or None,
                    "car_type": _text(self._subfield(record, "history_cases", "car_type")) or None,
                    "current_miles": _int(self._subfield(record, "history_cases", "current_miles")),
                    "service_suspension": _bool(self._subfield(record, "history_cases", "service_suspension")),
                    "safety_issue": _bool(self._subfield(record, "history_cases", "safety_issue")),
                    "description": _text(self._subfield(record, "history_cases", "problem_desc", "description")),
                    "reporter": _text(self._subfield(record, "history_cases", "reporter")) or None,
                    "request_date": _text(self._subfield(record, "history_cases", "request_date")),
                    "importance_label": _text(self._subfield(record, "history_cases", "importance_label")) or None,
                    "issue_type": _text(self._subfield(record, "history_cases", "issue_type")) or None,
                    "fault_type": _text(self._subfield(record, "history_cases", "fault_type")) or None,
                    "repair_plan": _text(self._subfield(record, "history_cases", "repair_plan")) or None,
                    "senior_required": _bool(self._subfield(record, "history_cases", "senior_required")),
                    "research_required": _bool(self._subfield(record, "history_cases", "research_required")),
                    "maintenance_members": _split_people(self._subfield(record, "history_cases", "maintenance_members")),
                    "spares": spares,
                }
            )
        return cases

    def _validate_sources(self, sources: Mapping[str, Any]) -> list[str]:
        warnings: list[str] = []
        vehicles = sources.get("vehicles", {})
        customers = sources.get("customers", {})
        parts_catalog = sources.get("parts_catalog", {})
        material_codes = sources.get("material_codes", {})
        pricing = sources.get("pricing", {})
        inventory = sources.get("inventory", {})
        history_cases = sources.get("history_cases", [])
        senior_skills = sources.get("senior_skills", {})
        staff_schedule = sources.get("staff_schedule", {})
        engineer_userids = sources.get("engineer_userids", {})

        if not vehicles:
            warnings.append("vehicles are empty")
        for plate, row in vehicles.items():
            if not row.get("car_type"):
                warnings.append(f"vehicle {plate} is missing car_type")
            customer_name = row.get("customer_name")
            if customer_name and customer_name not in customers:
                warnings.append(f"vehicle {plate} customer is missing from customers: {customer_name}")
            if row.get("car_type"):
                try:
                    resolve_parts_sheet_name(str(row.get("car_type") or ""), parts_catalog)
                except ValueError:
                    warnings.append(f"car_type is missing parts catalog: {row.get('car_type')}")

        for _model, rows in parts_catalog.items():
            for item in rows:
                code = str(item.get("code") or "")
                mapped = material_codes.get(code, {})
                new_code = mapped.get("new_code") or code
                if code and code not in material_codes:
                    warnings.append(f"material is missing code mapping: {code}")
                if new_code and new_code not in pricing:
                    warnings.append(f"material is missing pricing: {new_code}")
                if new_code and new_code not in inventory:
                    warnings.append(f"material is missing inventory: {new_code}")

        if not history_cases:
            warnings.append("history cases are empty")
        for case in history_cases:
            if not case.get("description"):
                warnings.append(f"history case is missing problem description: {case.get('request_id')}")
            plate = case.get("car_id")
            if plate and plate not in vehicles:
                warnings.append(f"history vehicle is missing from vehicles: {plate}")

        if not sources.get("distance_matrix"):
            warnings.append("distance matrix is empty; proposal travel distance will use fallback values")
        if not staff_schedule:
            warnings.append("staff schedule is empty")
        if not senior_skills:
            warnings.append("senior skills are empty")
        for name in staff_schedule:
            if name not in senior_skills:
                warnings.append(f"scheduled staff is missing skill row: {name}")
            if name not in engineer_userids:
                warnings.append(f"engineer is missing WeCom userid mapping: {name}")
        return warnings[:200]

    def _write_cache(self, snapshot: ReferenceDataSnapshot) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(asdict(snapshot), ensure_ascii=False, indent=2), encoding="utf-8")

    def _read_cache(self) -> ReferenceDataSnapshot | None:
        if not self.cache_path.exists():
            return None
        payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        sources = {
            "vehicles": payload.get("vehicles", {}),
            "customers": payload.get("customers", {}),
            "parts_catalog": payload.get("parts_catalog", {}),
            "material_codes": payload.get("material_codes", {}),
            "pricing": payload.get("pricing", {}),
            "inventory": payload.get("inventory", {}),
            "distance_matrix": payload.get("distance_matrix", {}),
            "senior_skills": payload.get("senior_skills", {}),
            "staff_schedule": payload.get("staff_schedule", {}),
            "history_cases": payload.get("history_cases", []),
        }
        return ReferenceDataSnapshot.from_sources(
            sources=sources,
            snapshot_id=str(payload.get("snapshot_id") or "jiandaoyun:cache"),
            source=str(payload.get("source") or "jiandaoyun-cache"),
            fetched_at=payload.get("fetched_at"),
            expires_at=payload.get("expires_at"),
            engineer_userids=payload.get("engineer_userids") or {},
            validation_warnings=payload.get("validation_warnings") or ["using cached Jiandaoyun reference snapshot"],
        )

    def _missing_required_field_map(self) -> list[str]:
        required = dict(self.REQUIRED_FIELD_MAP)
        if self.forms.get("engineer_users"):
            required["engineer_users"] = {"engineer_name", "wecom_userid"}
        for group, fields in self.OPTIONAL_FIELD_MAP.items():
            if self.forms.get(group):
                required[group] = fields

        missing: list[str] = []
        for group, fields in required.items():
            group_map = self.field_map.get(group, {})
            for field in sorted(fields):
                if not str(group_map.get(field) or "").strip():
                    missing.append(f"{group}.{field}")
        return missing
