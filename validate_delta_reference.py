from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from openpyxl import load_workbook


ROOT = Path(r"C:\Users\18762\Documents\delta_service")
DATA_DIR = ROOT / ".local" / "delta-reference"
REPORT_JSON = ROOT / "delta-reference-validation.json"
REPORT_MD = ROOT / "delta-reference-validation.md"


def find_headers(ws, row: int) -> set[str]:
    return {str(cell.value).strip() for cell in ws[row] if cell.value is not None and str(cell.value).strip()}


def find_anywhere(ws, names: Iterable[str], max_rows: int = 8) -> set[str]:
    wanted = set(names)
    found: set[str] = set()
    for row in ws.iter_rows(min_row=1, max_row=max_rows, values_only=True):
        for value in row:
            text = str(value).strip() if value is not None else ""
            if text in wanted:
                found.add(text)
    return found


def count_data_rows(ws, min_row: int, required_col: int = 1) -> int:
    total = 0
    for row in ws.iter_rows(min_row=min_row, values_only=True):
        value = row[required_col - 1] if len(row) >= required_col else None
        if value not in (None, ""):
            total += 1
    return total


def check_headers(result: dict, workbook: Path, sheet_name: str, row: int, required: list[str], min_data_row: int = 2) -> None:
    wb = load_workbook(workbook, data_only=True, read_only=True)
    if sheet_name not in wb.sheetnames:
        result["checks"].append({
            "file": workbook.name,
            "sheet": sheet_name,
            "ok": False,
            "message": "sheet 缺失",
            "missing_headers": required,
        })
        return
    ws = wb[sheet_name]
    headers = find_headers(ws, row)
    missing = [name for name in required if name not in headers]
    result["checks"].append({
        "file": workbook.name,
        "sheet": sheet_name,
        "ok": not missing,
        "message": f"表头行 {row}，数据行数约 {count_data_rows(ws, min_data_row)}",
        "missing_headers": missing,
    })


def main() -> None:
    required_files = [
        "一车一档_一矿一档_大工技能_排班.xlsx",
        "维修历史记录.xlsx",
        "地理位置.xlsx",
        "售后物料出库_车型到物料.xlsx",
        "售后服保仓最新安全库存表.xlsx",
        "一料多码.xlsx",
        "售后物料清单报价单.xlsx",
    ]
    result = {
        "data_dir": str(DATA_DIR),
        "ok": True,
        "files": [],
        "checks": [],
        "sample_vehicle_plates": [],
    }

    for name in required_files:
        path = DATA_DIR / name
        result["files"].append({
            "name": name,
            "exists": path.exists(),
            "size": path.stat().st_size if path.exists() else 0,
        })
        if not path.exists():
            result["ok"] = False

    if all((DATA_DIR / name).exists() for name in required_files):
        master = DATA_DIR / "一车一档_一矿一档_大工技能_排班.xlsx"
        check_headers(result, master, "一车一档", 1, [
            "车牌号", "整车车架号：", "车型", "客户名称", "出厂日期", "到矿验收日期", "质保到期日", "是否在保", "大修日期", "备注",
        ])
        check_headers(result, master, "一矿一档机会报表", 1, [
            "客户名称", "所属集团", "所属矿务局", "行政区域(省/自治区/直辖市)", "行政区域(市)",
            "行政区域(县/区)", "物料发货仓库", "维修距离（KM）", "维修大工责任人", "维修中工责任人", "德塔车辆台数",
        ])
        check_headers(result, master, "大工技能表", 1, [
            "姓名", "机械维修排查", "强电维修排查", "液压维修排查", "软件维修排查",
        ])

        wb = load_workbook(master, data_only=True, read_only=True)
        if "维修人员排班" in wb.sheetnames:
            ws = wb["维修人员排班"]
            dates = [cell.value for cell in ws[3][3:] if cell.value not in (None, "")]
            staff_rows = 0
            for row in ws.iter_rows(min_row=4, values_only=True):
                name = row[1] if len(row) > 1 else None
                position = row[2] if len(row) > 2 else None
                if name and position and "大工" in str(position):
                    staff_rows += 1
            result["checks"].append({
                "file": master.name,
                "sheet": "维修人员排班",
                "ok": bool(dates) and staff_rows > 0,
                "message": f"日期列 {len(dates)} 个，大工行 {staff_rows} 行",
                "missing_headers": [] if dates and staff_rows else ["第3行日期", "第2列姓名/第3列岗位含大工"],
            })
        else:
            result["checks"].append({"file": master.name, "sheet": "维修人员排班", "ok": False, "message": "sheet 缺失", "missing_headers": ["维修人员排班"]})

        if "一车一档" in wb.sheetnames:
            ws = wb["一车一档"]
            headers = {str(cell.value).strip(): idx for idx, cell in enumerate(ws[1]) if cell.value is not None}
            plate_col = headers.get("车牌号")
            if plate_col is not None:
                for row in ws.iter_rows(min_row=2, values_only=True):
                    plate = str(row[plate_col]).strip() if row[plate_col] is not None else ""
                    if plate:
                        result["sample_vehicle_plates"].append(plate)
                    if len(result["sample_vehicle_plates"]) >= 10:
                        break

        history = DATA_DIR / "维修历史记录.xlsx"
        wb_hist = load_workbook(history, data_only=True, read_only=True)
        if "售后申请" in wb_hist.sheetnames:
            ws = wb_hist["售后申请"]
            required = [
                "售后申请单号", "车辆识别码（车牌号）", "故障描述", "预定备件/维修件明细__备件物料编码",
                "预定备件/维修件明细__备件物料名称", "预定备件/维修件明细__申请数量",
            ]
            found = find_anywhere(ws, required, max_rows=8)
            missing = [name for name in required if name not in found]
            result["checks"].append({
                "file": history.name,
                "sheet": "售后申请",
                "ok": not missing,
                "message": f"前8行内找到 {len(found)}/{len(required)} 个关键表头",
                "missing_headers": missing,
            })
        else:
            result["checks"].append({"file": history.name, "sheet": "售后申请", "ok": False, "message": "sheet 缺失", "missing_headers": ["售后申请"]})

        distance = DATA_DIR / "地理位置.xlsx"
        wb_dist = load_workbook(distance, data_only=True, read_only=True)
        ws = wb_dist.worksheets[0]
        row_count = count_data_rows(ws, 2)
        header_count = len([cell.value for cell in ws[1] if cell.value not in (None, "")])
        result["checks"].append({
            "file": distance.name,
            "sheet": ws.title,
            "ok": row_count > 0 and header_count > 1,
            "message": f"地点列 {row_count} 行，目的地表头 {header_count} 个",
            "missing_headers": [] if row_count > 0 and header_count > 1 else ["距离矩阵行列"],
        })

        parts = DATA_DIR / "售后物料出库_车型到物料.xlsx"
        wb_parts = load_workbook(parts, data_only=True, read_only=True)
        valid_model_sheets = 0
        for ws in wb_parts.worksheets:
            if ws.title == "售后各车型出库总表":
                continue
            headers = find_headers(ws, 1)
            has_code = bool({"物料编码", "料号"} & headers)
            has_name = bool({"物料名称", "物料名称描述", "名称/规格"} & headers)
            if has_code and has_name:
                valid_model_sheets += 1
        result["checks"].append({
            "file": parts.name,
            "sheet": "车型 sheet",
            "ok": valid_model_sheets > 0,
            "message": f"有效车型 sheet {valid_model_sheets} 个",
            "missing_headers": [] if valid_model_sheets else ["物料编码/料号", "物料名称/物料名称描述/名称/规格"],
        })

        check_headers(result, DATA_DIR / "售后服保仓最新安全库存表.xlsx", load_workbook(DATA_DIR / "售后服保仓最新安全库存表.xlsx", read_only=True).worksheets[0].title, 1, [
            "物料代码", "车型", "深圳安全库存", "深圳仓结存数", "大柳塔安全库存", "大柳塔结存数", "宁煤安全库存", "宁煤仓结存数",
        ])
        check_headers(result, DATA_DIR / "一料多码.xlsx", load_workbook(DATA_DIR / "一料多码.xlsx", read_only=True).worksheets[0].title, 1, [
            "物料编号", "最新通用编号", "物料描述",
        ])
        check_headers(result, DATA_DIR / "售后物料清单报价单.xlsx", load_workbook(DATA_DIR / "售后物料清单报价单.xlsx", read_only=True).worksheets[0].title, 2, [
            "新物料编号", "新物料名称", "使用车型", "隶属子系统", "单个成本", "人工成本", "物料对外含税单价", "维修标准工时含税总价", "维修料工含税总价合计",
        ], min_data_row=3)

    result["ok"] = result["ok"] and all(check["ok"] for check in result["checks"])
    REPORT_JSON.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = ["# Delta 参考数据轻量校验报告", "", f"- 数据目录：`{DATA_DIR}`", f"- 总体结果：{'通过' if result['ok'] else '未通过'}", ""]
    lines.append("## 文件检查")
    lines.append("")
    lines.append("| 文件 | 存在 | 大小 |")
    lines.append("| --- | --- | --- |")
    for item in result["files"]:
        lines.append(f"| {item['name']} | {'是' if item['exists'] else '否'} | {item['size']} |")
    lines.append("")
    lines.append("## Sheet / 表头检查")
    lines.append("")
    lines.append("| 文件 | Sheet | 结果 | 说明 | 缺失项 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for check in result["checks"]:
        lines.append(f"| {check['file']} | {check['sheet']} | {'通过' if check['ok'] else '失败'} | {check['message']} | {', '.join(check['missing_headers'])} |")
    lines.append("")
    lines.append("## 可用于测试的车牌样例")
    lines.append("")
    for plate in result["sample_vehicle_plates"][:10]:
        lines.append(f"- `{plate}`")
    REPORT_MD.write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps({
        "ok": result["ok"],
        "report": str(REPORT_MD),
        "json": str(REPORT_JSON),
        "sample_vehicle_plates": result["sample_vehicle_plates"][:10],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
