from pathlib import Path
import re

from docx import Document
from docx.enum.text import WD_BREAK
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


ROOT = Path(r"C:\Users\18762\Documents\delta_service")
MD_PATH = ROOT / "api-doc.md"
OUT_PATH = ROOT / "DELTA维修请求系统接口文档.docx"


def set_cell_shading(cell, fill):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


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


def set_cell_width(cell, width_dxa):
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_w = tc_pr.find(qn("w:tcW"))
    if tc_w is None:
        tc_w = OxmlElement("w:tcW")
        tc_pr.append(tc_w)
    tc_w.set(qn("w:w"), str(width_dxa))
    tc_w.set(qn("w:type"), "dxa")


def set_paragraph_shading(paragraph, fill):
    p_pr = paragraph._p.get_or_add_pPr()
    shd = p_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        p_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def add_code_block(doc, code):
    for line in code.splitlines() or [""]:
        p = doc.add_paragraph(style="Code Block")
        set_paragraph_shading(p, "F4F6F9")
        run = p.add_run(line if line else " ")
        run.font.name = "Consolas"
        run._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor(31, 77, 120)


def add_table(doc, rows):
    clean_rows = []
    for row in rows:
        cols = [c.strip() for c in row.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{3,}:?", c or "") for c in cols):
            continue
        clean_rows.append(cols)
    if not clean_rows:
        return

    col_count = max(len(r) for r in clean_rows)
    for row in clean_rows:
        row.extend([""] * (col_count - len(row)))

    table = doc.add_table(rows=len(clean_rows), cols=col_count)
    table.style = "Table Grid"
    set_table_width(table)
    set_cell_margins(table)
    widths = [9360 // col_count] * col_count
    widths[-1] += 9360 - sum(widths)

    for r_idx, row in enumerate(clean_rows):
        for c_idx, value in enumerate(row):
            cell = table.cell(r_idx, c_idx)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            set_cell_width(cell, widths[c_idx])
            p = cell.paragraphs[0]
            p.style = doc.styles["Table Body"]
            run = p.add_run(value)
            run.font.size = Pt(9.5)
            run.font.name = "Calibri"
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
            if r_idx == 0:
                set_cell_shading(cell, "E8EEF5")
                run.bold = True
                run.font.color.rgb = RGBColor(11, 37, 69)
    doc.add_paragraph()


def configure_styles(doc):
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(1)
    section.bottom_margin = Inches(1)
    section.left_margin = Inches(1)
    section.right_margin = Inches(1)
    section.header_distance = Inches(0.492)
    section.footer_distance = Inches(0.492)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    normal.font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.25

    title = doc.styles["Title"]
    title.font.name = "Calibri"
    title._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    title.font.size = Pt(22)
    title.font.bold = True
    title.font.color.rgb = RGBColor(11, 37, 69)
    title.paragraph_format.space_after = Pt(10)

    for style_name, size, color, before, after in [
        ("Heading 1", 16, "2E74B5", 18, 10),
        ("Heading 2", 13, "2E74B5", 14, 7),
        ("Heading 3", 12, "1F4D78", 10, 5),
    ]:
        style = doc.styles[style_name]
        style.font.name = "Calibri"
        style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.line_spacing = 1.25

    if "Code Block" not in doc.styles:
        code_style = doc.styles.add_style("Code Block", WD_STYLE_TYPE.PARAGRAPH)
    else:
        code_style = doc.styles["Code Block"]
    code_style.font.name = "Consolas"
    code_style._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
    code_style.font.size = Pt(9)
    code_style.paragraph_format.left_indent = Inches(0.12)
    code_style.paragraph_format.right_indent = Inches(0.12)
    code_style.paragraph_format.space_before = Pt(2)
    code_style.paragraph_format.space_after = Pt(2)
    code_style.paragraph_format.line_spacing = 1.0

    if "Table Body" not in doc.styles:
        table_style = doc.styles.add_style("Table Body", WD_STYLE_TYPE.PARAGRAPH)
    else:
        table_style = doc.styles["Table Body"]
    table_style.font.name = "Calibri"
    table_style._element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    table_style.font.size = Pt(9.5)
    table_style.paragraph_format.space_after = Pt(0)
    table_style.paragraph_format.line_spacing = 1.15


def render_inline(paragraph, text):
    parts = re.split(r"(`[^`]+`)", text)
    for part in parts:
        if not part:
            continue
        if part.startswith("`") and part.endswith("`"):
            run = paragraph.add_run(part[1:-1])
            run.font.name = "Consolas"
            run._element.rPr.rFonts.set(qn("w:eastAsia"), "Consolas")
            run.font.size = Pt(9.5)
            run.font.color.rgb = RGBColor(31, 77, 120)
        else:
            paragraph.add_run(part)


def add_header_footer(doc):
    section = doc.sections[0]
    header = section.header
    hp = header.paragraphs[0]
    hp.text = "DELTA 维修请求系统接口文档"
    hp.style = doc.styles["Normal"]
    hp.runs[0].font.size = Pt(9)
    hp.runs[0].font.color.rgb = RGBColor(89, 103, 125)

    footer = section.footer
    fp = footer.paragraphs[0]
    fp.text = "API Base: http://119.91.218.45/customer_request/api"
    fp.style = doc.styles["Normal"]
    fp.runs[0].font.size = Pt(8)
    fp.runs[0].font.color.rgb = RGBColor(89, 103, 125)


def build_doc():
    md = MD_PATH.read_text(encoding="utf-8").splitlines()
    doc = Document()
    configure_styles(doc)
    add_header_footer(doc)

    table_buf = []
    code_buf = []
    in_code = False
    first_title = True

    def flush_table():
        nonlocal table_buf
        if table_buf:
            add_table(doc, table_buf)
            table_buf = []

    def flush_code():
        nonlocal code_buf
        if code_buf:
            add_code_block(doc, "\n".join(code_buf))
            code_buf = []

    for line in md:
        if line.startswith("```"):
            if in_code:
                flush_code()
                in_code = False
            else:
                flush_table()
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue
        if line.strip().startswith("|"):
            table_buf.append(line)
            continue
        flush_table()

        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# "):
            p = doc.add_paragraph(style="Title")
            render_inline(p, stripped[2:].strip())
            first_title = False
        elif stripped.startswith("## "):
            if not first_title:
                pass
            p = doc.add_paragraph(style="Heading 1")
            render_inline(p, stripped[3:].strip())
        elif stripped.startswith("### "):
            p = doc.add_paragraph(style="Heading 2")
            render_inline(p, stripped[4:].strip())
        elif stripped.startswith("- "):
            p = doc.add_paragraph(style="List Bullet")
            render_inline(p, stripped[2:].strip())
        elif re.match(r"^\d+\. ", stripped):
            p = doc.add_paragraph(style="List Number")
            render_inline(p, re.sub(r"^\d+\. ", "", stripped))
        else:
            p = doc.add_paragraph()
            render_inline(p, stripped)

    flush_table()
    flush_code()
    doc.save(OUT_PATH)
    return OUT_PATH


if __name__ == "__main__":
    print(build_doc())
