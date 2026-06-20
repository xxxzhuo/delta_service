from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


ROOT = Path(r"C:\Users\18762\Documents\delta_service")
RESULTS = ROOT / "split-flow-test-results.json"
CONTINUATION = ROOT / "split-flow-test-review-continuation.json"
REPORT_MD = ROOT / "split-flow-test-report-final.md"
REPORT_DOCX = ROOT / "两组真实参考数据流程测试报告.docx"


def latest_status(item: dict) -> str:
    listed = item.get("list_by_phone", {}).get("json") or []
    if listed:
        return str(listed[0].get("status") or "UNKNOWN")
    return "UNKNOWN"


def latest_id(item: dict):
    listed = item.get("list_by_phone", {}).get("json") or []
    latest = listed[0] if listed else {}
    return item.get("request_id") or latest.get("id") or latest.get("request_id") or ""


def build_markdown(results: dict, continuation: dict) -> str:
    cont_ok = sum(1 for item in continuation.get("decisions", []) if item.get("decision", {}).get("ok"))
    cont_total = len(continuation.get("decisions", []))
    summary_after = (continuation.get("summary_after") or {}).get("json") or {}
    work_orders_after = continuation.get("work_orders_after") or {}
    work_orders = work_orders_after.get("json") or []

    lines = [
        "# 两组真实参考数据流程测试报告",
        "",
        f"- 测试时间：{results['run_at']}",
        "- 测试对象：维修请求处理系统 MVP",
        "- 服务地址：http://119.91.218.45",
        "- API 基础路径：http://119.91.218.45/customer_request/api",
        "- 测试数据文件：`test-data-repair-requests-real-split.json`",
        "",
        "## 1. 总体结论",
        "",
        "- 健康检查、运行配置、调度登录、工程师登录均通过。",
        "- 两组数据共 20 条，首次提交成功 16 条，4 条提交时返回 500。",
        "- 16 条成功提交的数据均进入 `PENDING_REVIEW`，说明参考数据已被后端正常加载，Delta 处理链路可跑到审核阶段。",
        "- 首次按 `USE_A` 自动审核失败，原因是候选方案中的 `engineer_wecom_userid` 为空。",
        "- 补跑 `CUSTOM` 审核并补齐 `engineer_wecom_userid=SanFeng` 后，16 条审核全部成功，生成 16 个 `DISPATCHED` 工单。",
        "- 4 条 500 的后端日志原因为 `sqlite3.OperationalError: database is locked`，属于 SQLite 写入锁/并发处理问题，不是这 4 条业务数据本身字段不合法。",
        "",
        "## 2. 分组汇总",
        "",
        "| 分组 | 数据量 | 首次提交成功 | 查询成功 | 处理后状态 | 补跑审核成功 |",
        "| --- | ---: | ---: | ---: | --- | ---: |",
    ]

    for group in results["groups"]:
        statuses = Counter(latest_status(item) for item in group["submitted"])
        created_ok = sum(1 for item in group["submitted"] if item["create"].get("ok"))
        listed_ok = sum(1 for item in group["submitted"] if item.get("list_by_phone", {}).get("ok"))
        group_ids = {latest_id(item) for item in group["submitted"]}
        group_cont_ok = sum(
            1
            for item in continuation.get("decisions", [])
            if item.get("request_id") in group_ids and item.get("decision", {}).get("ok")
        )
        lines.append(
            f"| `{group['name']}` | {group['count']} | {created_ok} | {listed_ok} | "
            f"{', '.join(f'{k}:{v}' for k, v in statuses.items())} | {group_cont_ok} |"
        )

    lines += [
        "",
        "## 3. 审核与工单结果",
        "",
        f"- 补跑审核：{cont_ok}/{cont_total} 成功。",
        f"- 补跑后统计：`{json.dumps(summary_after, ensure_ascii=False)}`",
        f"- 工单查询：HTTP {work_orders_after.get('status')}，当前返回 {len(work_orders)} 条工单。",
        "",
        "| 工单状态 | 数量 |",
        "| --- | ---: |",
    ]
    for status, count in Counter(str(item.get("status") or "UNKNOWN") for item in work_orders).items():
        lines.append(f"| {status} | {count} |")
    lines.append("")

    for group in results["groups"]:
        lines += [
            f"## 4. 明细：`{group['name']}`",
            "",
            "| 序号 | 来源单号 | 车牌 | 手机 | 问题描述 | 首次提交 | 处理状态 | 请求ID |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for item in group["submitted"]:
            src = item.get("source") or {}
            payload = item["input"]
            lines.append(
                f"| {item['index']} | {src.get('_source_request_id', '')} | {payload.get('vehicle_plate')} | "
                f"{payload.get('customer_phone')} | {str(payload.get('problem_desc', '')).replace('|', '/')} | "
                f"HTTP {item['create'].get('status')} | {latest_status(item)} | {latest_id(item)} |"
            )
        lines.append("")

    lines += [
        "## 5. 问题与建议",
        "",
        "### 5.1 SQLite 写锁",
        "",
        "- 现象：第一组 4 条请求提交返回 500。",
        "- 日志原因：`sqlite3.OperationalError: database is locked`。",
        "- 建议：测试批量提交时降低并发/增加提交间隔；生产部署建议将 SQLite 切换为 PostgreSQL/MySQL，或至少调整 SQLite busy timeout 和 worker 写入策略。",
        "",
        "### 5.2 候选方案缺少工程师企业微信 userid",
        "",
        "- 现象：首次 `USE_A` 审核决策返回 400。",
        "- 原因：Delta 候选方案中 `engineer_name` 有值，但 `engineer_wecom_userid` 为空。",
        "- 处理：补跑时使用 `CUSTOM` 方案手动填入 `engineer_wecom_userid=SanFeng`，审核与派单均成功。",
        "- 建议：参考数据中的大工姓名需要建立到企业微信 userid 的映射，或后端在生成候选方案时按姓名补全 userid。",
        "",
        "## 6. 附件",
        "",
        "- 原始测试结果：`split-flow-test-results.json`",
        "- 补跑审核结果：`split-flow-test-review-continuation.json`",
    ]
    return "\n".join(lines)


def set_cell_shading(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def configure_doc(doc: Document) -> None:
    section = doc.sections[0]
    section.top_margin = Inches(0.8)
    section.bottom_margin = Inches(0.8)
    section.left_margin = Inches(0.75)
    section.right_margin = Inches(0.75)
    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.18
    title = doc.styles["Title"]
    title.font.name = "Calibri"
    title._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    title.font.size = Pt(21)
    title.font.bold = True
    title.font.color.rgb = RGBColor(11, 37, 69)
    for name, size, color in [("Heading 1", 15, "2E74B5"), ("Heading 2", 12, "1F4D78")]:
        st = doc.styles[name]
        st.font.name = "Calibri"
        st._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = RGBColor.from_string(color)
    if "Compact Table Text" not in doc.styles:
        st = doc.styles.add_style("Compact Table Text", WD_STYLE_TYPE.PARAGRAPH)
    else:
        st = doc.styles["Compact Table Text"]
    st.font.name = "Calibri"
    st._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    st.font.size = Pt(8.2)
    st.paragraph_format.space_after = Pt(0)


def add_table(doc: Document, rows: list[list[str]]) -> None:
    if not rows:
        return
    cols = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (cols - len(row)))
    table = doc.add_table(rows=len(rows), cols=cols)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = True
    for r_idx, row in enumerate(rows):
        for c_idx, value in enumerate(row):
            cell = table.cell(r_idx, c_idx)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            p = cell.paragraphs[0]
            p.style = doc.styles["Compact Table Text"]
            run = p.add_run(value)
            run.font.name = "Calibri"
            run.font.size = Pt(8.2)
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
            if r_idx == 0:
                set_cell_shading(cell, "E8EEF5")
                run.bold = True
    doc.add_paragraph()


def md_to_docx(md: str) -> None:
    doc = Document()
    configure_doc(doc)
    table_rows: list[list[str]] = []

    def flush_table() -> None:
        nonlocal table_rows
        if table_rows:
            add_table(doc, table_rows)
            table_rows = []

    for line in md.splitlines():
        stripped = line.strip()
        if not stripped:
            flush_table()
            continue
        if stripped.startswith("|"):
            cols = [c.strip() for c in stripped.strip("|").split("|")]
            if not all(set(c) <= {"-", ":"} and "-" in c for c in cols):
                table_rows.append(cols)
            continue
        flush_table()
        if stripped.startswith("# "):
            doc.add_paragraph(stripped[2:], style="Title")
        elif stripped.startswith("## "):
            doc.add_paragraph(stripped[3:], style="Heading 1")
        elif stripped.startswith("### "):
            doc.add_paragraph(stripped[4:], style="Heading 2")
        elif stripped.startswith("- "):
            doc.add_paragraph(stripped[2:], style="List Bullet")
        else:
            doc.add_paragraph(stripped)
    flush_table()
    doc.save(REPORT_DOCX)


def main() -> None:
    results = json.loads(RESULTS.read_text(encoding="utf-8"))
    continuation = json.loads(CONTINUATION.read_text(encoding="utf-8"))
    md = build_markdown(results, continuation)
    REPORT_MD.write_text(md, encoding="utf-8")
    md_to_docx(md)
    print(REPORT_MD)
    print(REPORT_DOCX)


if __name__ == "__main__":
    main()
