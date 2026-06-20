from pathlib import Path
import re

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


ROOT = Path(r"C:\Users\18762\Documents\delta_service")
MD_PATH = ROOT / "flow-test-report.md"
OUT_PATH = ROOT / "DELTA维修请求系统流程测试报告.docx"


def set_cell_shading(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_width(cell, width_dxa):
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_w = tc_pr.find(qn("w:tcW"))
    if tc_w is None:
        tc_w = OxmlElement("w:tcW")
        tc_pr.append(tc_w)
    tc_w.set(qn("w:w"), str(width_dxa))
    tc_w.set(qn("w:type"), "dxa")


def set_table_width(table, width_dxa=9360, indent_dxa=120):
    tbl_pr = table._tbl.tblPr
    tbl_w = tbl_pr.first_child_found_in("w:tblW")
    if tbl_w is None:
        tbl_w = OxmlElement("w:tblW")
        tbl_pr.append(tbl_w)
    tbl_w.set(qn("w:w"), str(width_dxa))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_ind = tbl_pr.first_child_found_in("w:tblInd")
    if tbl_ind is None:
        tbl_ind = OxmlElement("w:tblInd")
        tbl_pr.append(tbl_ind)
    tbl_ind.set(qn("w:w"), str(indent_dxa))
    tbl_ind.set(qn("w:type"), "dxa")
    table.autofit = False
    table.alignment = WD_TABLE_ALIGNMENT.LEFT


def set_cell_margins(table, top=80, start=120, bottom=80, end=120):
    tbl_pr = table._tbl.tblPr
    margins = tbl_pr.first_child_found_in("w:tblCellMar")
    if margins is None:
        margins = OxmlElement("w:tblCellMar")
        tbl_pr.append(margins)
    for m, v in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = margins.find(qn(f"w:{m}"))
        if node is None:
            node = OxmlElement(f"w:{m}")
            margins.append(node)
        node.set(qn("w:w"), str(v))
        node.set(qn("w:type"), "dxa")


def configure_styles(doc):
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(0.8)
    section.bottom_margin = Inches(0.8)
    section.left_margin = Inches(0.75)
    section.right_margin = Inches(0.75)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.2

    title = doc.styles["Title"]
    title.font.name = "Calibri"
    title._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    title.font.size = Pt(21)
    title.font.bold = True
    title.font.color.rgb = RGBColor(11, 37, 69)

    for name, size, color in [
        ("Heading 1", 15, "2E74B5"),
        ("Heading 2", 12, "1F4D78"),
    ]:
        st = doc.styles[name]
        st.font.name = "Calibri"
        st._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.color.rgb = RGBColor.from_string(color)
        st.paragraph_format.space_before = Pt(12)
        st.paragraph_format.space_after = Pt(6)

    if "Table Body Compact" not in doc.styles:
        table_style = doc.styles.add_style("Table Body Compact", WD_STYLE_TYPE.PARAGRAPH)
    else:
        table_style = doc.styles["Table Body Compact"]
    table_style.font.name = "Calibri"
    table_style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    table_style.font.size = Pt(8.5)
    table_style.paragraph_format.space_after = Pt(0)
    table_style.paragraph_format.line_spacing = 1.05


def render_inline(paragraph, text):
    parts = re.split(r"(`[^`]+`)", text)
    for part in parts:
        if not part:
            continue
        if part.startswith("`") and part.endswith("`"):
            run = paragraph.add_run(part[1:-1])
            run.font.name = "Consolas"
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
            run.font.size = Pt(8.5)
            run.font.color.rgb = RGBColor(31, 77, 120)
        else:
            paragraph.add_run(part)


def add_table(doc, rows):
    clean = []
    for row in rows:
        cols = [c.strip() for c in row.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{3,}:?", c or "") for c in cols):
            continue
        clean.append(cols)
    if not clean:
        return
    cols_count = max(len(r) for r in clean)
    for row in clean:
        row.extend([""] * (cols_count - len(row)))
    table = doc.add_table(rows=len(clean), cols=cols_count)
    table.style = "Table Grid"
    set_table_width(table)
    set_cell_margins(table)
    base = 9360 // cols_count
    widths = [base] * cols_count
    widths[-1] += 9360 - sum(widths)
    if cols_count == 8:
        widths = [520, 900, 1300, 1000, 1450, 800, 800, 2590]
    elif cols_count == 3:
        widths = [2400, 1400, 5560]

    for r_idx, row in enumerate(clean):
        for c_idx, value in enumerate(row):
            cell = table.cell(r_idx, c_idx)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            set_cell_width(cell, widths[c_idx])
            p = cell.paragraphs[0]
            p.style = doc.styles["Table Body Compact"]
            run = p.add_run(value)
            run.font.size = Pt(8.5)
            run.font.name = "Calibri"
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
            if r_idx == 0:
                set_cell_shading(cell, "E8EEF5")
                run.bold = True
                run.font.color.rgb = RGBColor(11, 37, 69)
    doc.add_paragraph()


def build():
    doc = Document()
    configure_styles(doc)
    md = MD_PATH.read_text(encoding="utf-8").splitlines()
    table_buf = []

    def flush_table():
        nonlocal table_buf
        if table_buf:
            add_table(doc, table_buf)
            table_buf = []

    for line in md:
        stripped = line.strip()
        if not stripped:
            flush_table()
            continue
        if stripped.startswith("|"):
            table_buf.append(stripped)
            continue
        flush_table()
        if stripped.startswith("# "):
            p = doc.add_paragraph(style="Title")
            render_inline(p, stripped[2:])
        elif stripped.startswith("## "):
            p = doc.add_paragraph(style="Heading 1")
            render_inline(p, stripped[3:])
        elif stripped.startswith("- "):
            p = doc.add_paragraph(style="List Bullet")
            render_inline(p, stripped[2:])
        else:
            p = doc.add_paragraph()
            render_inline(p, stripped)

    flush_table()
    doc.save(OUT_PATH)
    print(OUT_PATH)


if __name__ == "__main__":
    build()
