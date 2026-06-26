from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


PRICING_PREFIX = "15_"


def _text(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() == "nan":
        return ""
    return text


def _num_text(value: Any) -> str:
    text = _text(value).replace(",", "")
    if not text:
        return ""
    try:
        number = float(text)
    except ValueError:
        return text
    if number.is_integer():
        return str(int(number))
    return f"{number:.6f}".rstrip("0").rstrip(".")


def _safe_float(value: Any, default: float = 0.0) -> float:
    text = _text(value).replace(",", "")
    if not text:
        return default
    try:
        return float(text)
    except ValueError:
        return default


def _pricing_file(csv_dir: Path) -> Path:
    matches = sorted(csv_dir.glob(f"{PRICING_PREFIX}*.csv"))
    if not matches:
        raise FileNotFoundError(f"pricing csv with prefix {PRICING_PREFIX!r} not found under {csv_dir}")
    return matches[0]


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), [dict(row) for row in reader]


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def _load_material_updates(path: Path) -> dict[str, dict[str, str]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet = workbook[workbook.sheetnames[0]]
    updates: dict[str, dict[str, str]] = {}
    for row in sheet.iter_rows(min_row=3, values_only=True):
        if not row:
            continue
        code = _text(row[1] if len(row) > 1 else "")
        if not code:
            continue
        unit_cost = _safe_float(row[8] if len(row) > 8 else "")
        unit_price = _safe_float(row[9] if len(row) > 9 else "")
        labor_price = _safe_float(row[10] if len(row) > 10 else "")
        price_factor = ""
        if unit_cost:
            price_factor = _num_text(unit_price / unit_cost)
        updates[code] = {
            "物料编码(material_code)": code,
            "新物料名称(new_name)": _text(row[3] if len(row) > 3 else "") or _text(row[2] if len(row) > 2 else ""),
            "物料名称(material_name)": _text(row[2] if len(row) > 2 else "") or _text(row[3] if len(row) > 3 else ""),
            "适用车型(car_type)": _text(row[4] if len(row) > 4 else ""),
            "子系统(subsystem)": _text(row[5] if len(row) > 5 else ""),
            "分类(category)": "",
            "数量(quantity)": _num_text(row[6] if len(row) > 6 else "") or "1",
            "价格系数(price_factor)": price_factor,
            "单个成本(unit_cost)": _num_text(row[8] if len(row) > 8 else ""),
            "人工成本(labor_cost)": _num_text(row[7] if len(row) > 7 else ""),
            "物料含税单价(unit_price)": _num_text(row[9] if len(row) > 9 else ""),
            "工时含税价格(labor_price)": _num_text(row[10] if len(row) > 10 else ""),
            "料工含税总价(total_price)": _num_text(unit_price + labor_price),
            "100KM内上门服务费(base_service_fee)": _num_text(row[11] if len(row) > 11 else ""),
            "免费公里数(distance_included_km)": "100",
            "超距每公里收费(distance_extra_fee_per_km)": "1.5",
            "价格来源(source)": path.name,
            "价格更新时间(updated_at)": datetime.now().isoformat(timespec="seconds"),
        }
    return updates


def _load_software_rows(path: Path) -> list[dict[str, str]]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    sheet = workbook[workbook.sheetnames[0]]
    rows: list[dict[str, str]] = []
    for row in sheet.iter_rows(min_row=6, values_only=True):
        if not row:
            continue
        name = _text(row[1] if len(row) > 1 else "")
        if not name or name.startswith("合计"):
            continue
        rows.append(
            {
                "service_name": name,
                "material_code": _text(row[2] if len(row) > 2 else ""),
                "unit": _text(row[3] if len(row) > 3 else ""),
                "quantity": _num_text(row[4] if len(row) > 4 else ""),
                "software_unit_price": _num_text(row[5] if len(row) > 5 else ""),
                "software_total_price": _num_text(row[6] if len(row) > 6 else ""),
                "installation_price": _num_text(row[7] if len(row) > 7 else ""),
                "total_price": _num_text(row[8] if len(row) > 8 else ""),
                "remark": _text(row[9] if len(row) > 9 else ""),
                "source": path.name,
            }
        )
    return rows


def update_pricing_csv(
    *,
    csv_dir: Path,
    material_xlsx: Path,
    software_xlsx: Path | None,
    report_json: Path,
    apply: bool,
) -> dict[str, Any]:
    pricing_path = _pricing_file(csv_dir)
    fieldnames, rows = _read_csv(pricing_path)
    code_field = "物料编码(material_code)"
    if code_field not in fieldnames:
        raise ValueError(f"{pricing_path} missing {code_field}")
    rows_before = len(rows)

    extra_fields = [
        "100KM内上门服务费(base_service_fee)",
        "免费公里数(distance_included_km)",
        "超距每公里收费(distance_extra_fee_per_km)",
        "价格来源(source)",
        "价格更新时间(updated_at)",
    ]
    for field in extra_fields:
        if field not in fieldnames:
            fieldnames.append(field)

    material_updates = _load_material_updates(material_xlsx)
    row_by_code = {_text(row.get(code_field)): row for row in rows if _text(row.get(code_field))}
    unique_codes_before = len(row_by_code)
    updated = 0
    appended = 0
    changed_examples: list[dict[str, str]] = []
    for code, update in material_updates.items():
        old = row_by_code.get(code)
        if old is None:
            rows.append({field: update.get(field, "") for field in fieldnames})
            row_by_code[code] = rows[-1]
            appended += 1
            continue
        before = {field: old.get(field, "") for field in update}
        category = old.get("分类(category)", "")
        old.update(update)
        if category and not old.get("分类(category)"):
            old["分类(category)"] = category
        after = {field: old.get(field, "") for field in update}
        if before != after:
            updated += 1
            if len(changed_examples) < 20:
                changed_examples.append(
                    {
                        "material_code": code,
                        "before_total_price": before.get("料工含税总价(total_price)", ""),
                        "after_total_price": after.get("料工含税总价(total_price)", ""),
                        "base_service_fee": after.get("100KM内上门服务费(base_service_fee)", ""),
                    }
                )

    software_rows = _load_software_rows(software_xlsx) if software_xlsx else []
    software_missing_codes = [row for row in software_rows if not row["material_code"]]
    report = {
        "pricing_csv": str(pricing_path),
        "apply": apply,
        "material_xlsx": str(material_xlsx),
        "material_update_rows": len(material_updates),
        "existing_rows_before": rows_before,
        "unique_codes_before": unique_codes_before,
        "updated_rows": updated,
        "appended_rows": appended,
        "rows_after": len(rows),
        "distance_billing_policy": {
            "included_km": 100,
            "extra_fee_per_km": 1.5,
            "base_service_fee_source": "100KM内上门服务费(base_service_fee)",
        },
        "changed_examples": changed_examples,
        "software_xlsx": str(software_xlsx) if software_xlsx else "",
        "software_rows": len(software_rows),
        "software_rows_missing_material_code": len(software_missing_codes),
        "software_missing_code_examples": software_missing_codes[:20],
    }

    report_json.parent.mkdir(parents=True, exist_ok=True)
    report_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if apply:
        _write_csv(pricing_path, fieldnames, rows)
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv-dir", required=True, type=Path)
    parser.add_argument("--material-xlsx", required=True, type=Path)
    parser.add_argument("--software-xlsx", type=Path)
    parser.add_argument("--report-json", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    report = update_pricing_csv(
        csv_dir=args.csv_dir,
        material_xlsx=args.material_xlsx,
        software_xlsx=args.software_xlsx,
        report_json=args.report_json,
        apply=args.apply,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
