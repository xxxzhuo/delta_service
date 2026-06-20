"""Loader for the `一矿一档机会报表` customer sheet."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..io.excel_io import join_location, safe_float, safe_int, sheet_header_map


def load_customer_master(inputs_dir: Path) -> dict[str, dict[str, Any]]:
    """Load customer/mining-site rows keyed by customer name."""

    path = inputs_dir / "一车一档_一矿一档_大工技能_排班.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True)["一矿一档机会报表"]
    header = sheet_header_map(sheet, header_row=1)
    customers: dict[str, dict[str, Any]] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        customer_name = str(row[header["客户名称"]] or "").strip()
        if not customer_name:
            continue
        province = str(row[header["行政区域(省/自治区/直辖市)"]] or "").strip()
        city = str(row[header["行政区域(市)"]] or "").strip()
        county = str(row[header["行政区域(县/区)"]] or "").strip()
        customers[customer_name] = {
            "umbrella_group": str(row[header["所属集团"]] or "").strip() or None,
            "company_name": str(row[header["所属矿务局"]] or "").strip() or None,
            "customer_name": customer_name,
            "province": province or None,
            "city": city or None,
            "county": county or None,
            "location": join_location(province, city, county),
            "warehouse": str(row[header["物料发货仓库"]] or "").strip() or None,
            "distance_for_maintanence": safe_float(row[header["维修距离（KM）"]]),
            "senior_maintenance": str(row[header["维修大工责任人"]] or "").strip() or None,
            "junior_maintenance": str(row[header["维修中工责任人"]] or "").strip() or None,
            "number_of_cars": safe_int(row[header["德塔车辆台数"]]),
        }
    return customers

