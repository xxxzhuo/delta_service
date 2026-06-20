"""Loader for the `一车一档` vehicle workbook sheet."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..io.excel_io import bool_from_value, excelish_to_date_string, sheet_header_map
from ..vehicle_plate import normalize_vehicle_plate


def load_vehicle_master(inputs_dir: Path) -> dict[str, dict[str, Any]]:
    """Load vehicles keyed by plate number and, when present, VIN aliases.

    The staged vehicle sheet currently lacks a reliable mileage column even
    though `statement_1.md` includes `current_miles`.  v2 preserves the field
    and lets the orchestrator fill it from history when possible, while keeping
    the source gap visible.
    """

    path = inputs_dir / "一车一档_一矿一档_大工技能_排班.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True)["一车一档"]
    header = sheet_header_map(sheet, header_row=1)
    vehicles: dict[str, dict[str, Any]] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        plate = normalize_vehicle_plate(row[header["车牌号"]])
        vin = normalize_vehicle_plate(row[header["整车车架号："]])
        primary_key = plate or vin
        if not primary_key:
            continue
        payload = {
            "car_id": primary_key,
            "vehicle_plate": plate,
            "entity_id": vin or None,
            "car_type": str(row[header["车型"]] or "").strip(),
            "customer_name": str(row[header["客户名称"]] or "").strip(),
            "date_manufacturing": excelish_to_date_string(row[header["出厂日期"]]),
            "date_delivered": excelish_to_date_string(row[header["到矿验收日期"]]),
            "date_warranty_expire": excelish_to_date_string(row[header["质保到期日"]]),
            "valid_warranty": bool_from_value(row[header["是否在保"]]),
            "date_last_maintenance": excelish_to_date_string(row[header["大修日期"]]),
            "current_miles": 0,
            "battery": str(row[header["备注"]] or "").strip() or None,
        }
        vehicles[primary_key] = payload
        if plate and vin and vin not in vehicles:
            vehicles[vin] = payload | {"car_id": vin}
    return vehicles
