"""Ticket reports as PDF (fpdf2) and Word (python-docx), in two styles: "pulse" (lavender and
indigo, the portal's look) and "formal" (white page, navy). A4 portrait, no page numbers."""
import io
import os
import re
from typing import Dict, List

from fpdf import FPDF
from fpdf.enums import TableHeadingsDisplay
from fpdf.fonts import FontFace

from .report_builder import md_pdf

HERE = os.path.dirname(__file__)
FONT_DIR = os.path.join(HERE, "static", "fonts", "ttf")
LOGO = os.path.join(HERE, "static", "img", "pulse-mark.png")

INK = (13, 37, 61)
MUTE = (91, 106, 125)
STYLE = {
    "pulse": {"accent": (83, 58, 253), "head_fg": (255, 255, 255), "key_bg": (244, 241, 255), "key_fg": (58, 69, 96),
              "line": (227, 221, 251), "band": (237, 233, 255), "title": INK, "label": "Ticket report"},
    "formal": {"accent": (45, 63, 92), "head_fg": (255, 255, 255), "key_bg": (45, 63, 92), "key_fg": (255, 255, 255),
               "line": (214, 220, 232), "band": None, "title": (45, 63, 92), "label": "TICKET REPORT"},
}


def _hex(rgb) -> str:
    return "%02X%02X%02X" % tuple(rgb)


# ------------------------------------------------------------------ PDF
class _PDF(FPDF):
    def __init__(self, footer_text: str):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.add_font("Inter", "", os.path.join(FONT_DIR, "Inter-Regular.ttf"))
        self.add_font("Inter", "B", os.path.join(FONT_DIR, "Inter-SemiBold.ttf"))
        self.add_font("Inter", "I", os.path.join(FONT_DIR, "Inter-Regular.ttf"))
        self.add_font("Inter", "BI", os.path.join(FONT_DIR, "Inter-SemiBold.ttf"))
        self.set_margins(18, 16, 18)
        self.set_auto_page_break(True, margin=18)
        self.footer_text = footer_text

    def footer(self):
        self.set_y(-12)
        self.set_font("Inter", "", 7.5)
        self.set_text_color(*MUTE)
        self.cell(0, 5, self.footer_text)


def _pdf_head(pdf: _PDF, st: Dict, report: dict, made_at: str) -> None:
    title = "%s · %s" % (report.get("number", ""), report.get("title", "")) if report.get("title") else report.get("number", "")
    meta = " · ".join(x for x in (report.get("parent_name", ""), made_at) if x)
    if st["band"]:
        pdf.set_fill_color(*st["band"])
        pdf.rect(0, 0, pdf.w, 46, "F")
        if os.path.exists(LOGO):
            pdf.image(LOGO, x=18, y=10, h=7)
        pdf.set_xy(30, 10.5)
        pdf.set_font("Inter", "B", 11)
        pdf.set_text_color(*INK)
        pdf.cell(30, 6, "pulse")
        pdf.set_xy(18, 21)
        pdf.set_font("Inter", "B", 17)
        pdf.multi_cell(pdf.epw, 7.5, title, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Inter", "", 9)
        pdf.set_text_color(*MUTE)
        pdf.cell(0, 5, "%s · %s" % (st["label"], meta), new_x="LMARGIN", new_y="NEXT")
        pdf.set_y(max(pdf.get_y(), 46) + 8)
        return
    if os.path.exists(LOGO):
        pdf.image(LOGO, x=pdf.w - 18 - 14, y=16, h=9)
    pdf.set_font("Inter", "B", 8.5)
    pdf.set_text_color(*st["accent"])
    pdf.cell(0, 5, st["label"], new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Inter", "B", 18)
    pdf.set_text_color(*st["title"])
    pdf.multi_cell(pdf.epw - 20, 8, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Inter", "", 9)
    pdf.set_text_color(*MUTE)
    pdf.cell(0, 5.5, meta, new_x="LMARGIN", new_y="NEXT")
    pdf.set_draw_color(*st["accent"])
    pdf.set_line_width(0.8)
    y = pdf.get_y() + 2
    pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
    pdf.set_line_width(0.2)
    pdf.set_y(y + 7)


def _pdf_heading(pdf: _PDF, st: Dict, n: int, text: str, style: str) -> None:
    if pdf.get_y() > pdf.h - 50:
        pdf.add_page()
    y = pdf.get_y()
    if style == "pulse":
        pdf.set_fill_color(*st["accent"])
        pdf.ellipse(pdf.l_margin, y, 7, 7, "F")
        pdf.set_xy(pdf.l_margin, y + 0.6)
        pdf.set_font("Inter", "B", 9)
        pdf.set_text_color(255, 255, 255)
        pdf.cell(7, 6, str(n), align="C")
        pdf.set_xy(pdf.l_margin + 10, y)
        pdf.set_font("Inter", "B", 13.5)
        pdf.set_text_color(*INK)
        pdf.multi_cell(pdf.epw - 10, 7, text, new_x="LMARGIN", new_y="NEXT")
    else:
        pdf.set_font("Inter", "B", 13.5)
        pdf.set_text_color(*st["accent"])
        pdf.multi_cell(0, 7, "%d   %s" % (n, text), new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(*st["line"])
        pdf.line(pdf.l_margin, pdf.get_y() + 1, pdf.w - pdf.r_margin, pdf.get_y() + 1)
    pdf.ln(4)


def _pdf_table(pdf: _PDF, st: Dict, head: List[str], rows: List[List[str]], widths=None, key_col=False) -> None:
    pdf.set_font("Inter", "", 8.5)
    pdf.set_text_color(*INK)
    pdf.set_draw_color(*st["line"])
    pdf.set_fill_color(255, 255, 255)
    plain = FontFace(color=INK, fill_color=(255, 255, 255))
    kw = dict(col_widths=widths, line_height=4.6, padding=1.6, borders_layout="ALL", text_align="LEFT",
              repeat_headings=TableHeadingsDisplay.ON_TOP_OF_EVERY_PAGE)
    if key_col:
        kw["first_row_as_headings"] = False
    else:
        kw["headings_style"] = FontFace(emphasis="BOLD", color=st["head_fg"], fill_color=st["accent"])
    with pdf.table(**kw) as t:
        if not key_col:
            r = t.row()
            for h in head:
                r.cell(str(h))
        for row in rows:
            r = t.row()
            for i, v in enumerate(row):
                if key_col and i == 0:
                    r.cell(str(v), style=FontFace(emphasis="BOLD", color=st["key_fg"], fill_color=st["key_bg"]))
                else:
                    r.cell(str(v), style=plain)
    pdf.ln(4)


def _pdf_table_title(pdf: _PDF, text: str) -> None:
    if pdf.get_y() > pdf.h - 45:      # keep the title with the table's first rows
        pdf.add_page()
    pdf.set_font("Inter", "B", 10)
    pdf.set_text_color(*INK)
    pdf.multi_cell(0, 5.5, text, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)


def _pdf_image(pdf: _PDF, path: str, im: Dict) -> None:
    if not os.path.exists(path):
        return
    w = pdf.epw if im.get("width", "full") == "full" else pdf.epw / 2
    ratio = (im.get("h") or 1) / float(im.get("w") or 1)
    h = w * ratio
    if h > 170:
        h = 170
        w = h / ratio
    if pdf.get_y() + h + 8 > pdf.page_break_trigger:
        pdf.add_page()
    x = pdf.l_margin + (pdf.epw - w) / 2
    pdf.image(path, x=x, y=pdf.get_y(), w=w, h=h)
    pdf.set_y(pdf.get_y() + h + 1.5)
    if im.get("caption"):
        pdf.set_font("Inter", "", 8)
        pdf.set_text_color(*MUTE)
        pdf.multi_cell(0, 4.2, im["caption"], align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)


def build_pdf(doc: Dict, style: str, upload_root: str) -> bytes:
    from .ticket_reports import image_path

    st = STYLE.get(style, STYLE["pulse"])
    report = doc["report"]
    pdf = _PDF("Pulse · Ticket report %s" % report.get("number", ""))
    pdf.add_page()
    _pdf_head(pdf, st, report, doc.get("made_at", ""))
    if not doc["sections"]:
        pdf.set_font("Inter", "", 10)
        pdf.set_text_color(*MUTE)
        pdf.cell(0, 6, "This report has no sections yet.")
    for n, s in enumerate(doc["sections"], 1):
        _pdf_heading(pdf, st, n, s["title"], style)
        for b in s["fields"]:
            if b["kind"] == "table":
                _pdf_table_title(pdf, b["title"])
                _pdf_table(pdf, st, b["head"], b["rows"])
            else:
                _pdf_table(pdf, st, [], b["rows"], widths=(34, 66), key_col=True)
        for p in s["paragraphs"]:
            if p.get("title"):
                pdf.set_font("Inter", "B", 10.5)
                pdf.set_text_color(*st["accent"] if style == "pulse" else st["title"])
                pdf.multi_cell(0, 5.5, p["title"], new_x="LMARGIN", new_y="NEXT")
                pdf.ln(1)
            if p.get("text", "").strip():
                pdf.set_font("Inter", "", 9.5)
                pdf.set_text_color(*INK)
                pdf.multi_cell(0, 5, md_pdf(p["text"]), markdown=True, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(3)
        for im in s["images"]:
            _pdf_image(pdf, image_path(upload_root, report, im), im)
        for t in s["tables"]:
            if t.get("title"):
                _pdf_table_title(pdf, t["title"])
            _pdf_table(pdf, st, t["head"], t["rows"] or [[""] * len(t["head"])])
        pdf.ln(2)
    return bytes(pdf.output())


# ------------------------------------------------------------------ Word
INLINE = re.compile(r"(\*\*.+?\*\*|\+\+.+?\+\+|==.+?==|(?<![\w*])\*(?!\s).+?\*(?![\w*])|\[[^\]]+\]\(https?://[^)\s]+\))")


def _runs(par, text: str, color=None) -> None:
    from docx.enum.text import WD_COLOR_INDEX
    from docx.shared import RGBColor

    for part in INLINE.split(text):
        if not part:
            continue
        run_text, kw = part, {}
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            run_text, kw = part[2:-2], {"bold": True}
        elif part.startswith("++") and part.endswith("++") and len(part) > 4:
            run_text, kw = part[2:-2], {"underline": True}
        elif part.startswith("==") and part.endswith("==") and len(part) > 4:
            run_text, kw = part[2:-2], {"hl": True}
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            run_text, kw = part[1:-1], {"italic": True}
        elif part.startswith("[") and "](" in part:
            m = re.match(r"\[([^\]]+)\]\((.+)\)", part)
            run_text = "%s (%s)" % (m.group(1), m.group(2)) if m else part
        r = par.add_run(run_text)
        r.bold = kw.get("bold")
        r.italic = kw.get("italic")
        r.underline = kw.get("underline")
        if kw.get("hl"):
            r.font.highlight_color = WD_COLOR_INDEX.YELLOW
        if color:
            r.font.color.rgb = RGBColor(*color)


def _md_docx(document, text: str) -> None:
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        ul = re.match(r"^\s*[-*]\s+(.*)", line)
        ol = re.match(r"^\s*\d+[.)]\s+(.*)", line)
        if ul:
            _runs(document.add_paragraph(style="List Bullet"), ul.group(1))
        elif ol:
            _runs(document.add_paragraph(style="List Number"), ol.group(1))
        elif line.strip():
            _runs(document.add_paragraph(), line.strip())


def _shade(cell, rgb) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), _hex(rgb))
    tc.append(shd)


def _borders(table, rgb) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tbl_pr = table._tbl.tblPr
    b = OxmlElement("w:tblBorders")
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement("w:%s" % side)
        e.set(qn("w:val"), "single")
        e.set(qn("w:sz"), "4")
        e.set(qn("w:space"), "0")
        e.set(qn("w:color"), _hex(rgb))
        b.append(e)
    tbl_pr.append(b)


def _repeat_header(row) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tr_pr = row._tr.get_or_add_trPr()
    h = OxmlElement("w:tblHeader")
    h.set(qn("w:val"), "true")
    tr_pr.append(h)


def _cell_text(cell, text: str, bold=False, color=None, size=9) -> None:
    from docx.shared import Pt, RGBColor

    cell.text = ""
    p = cell.paragraphs[0]
    r = p.add_run(str(text))
    r.bold = bold
    r.font.size = Pt(size)
    if color:
        r.font.color.rgb = RGBColor(*color)


def _docx_table_title(d, text: str) -> None:
    from docx.shared import Pt

    p = d.add_paragraph()
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    r.bold, r.font.size = True, Pt(10.5)


def _docx_table(d, st: Dict, head: List[str], rows: List[List[str]]) -> None:
    t = d.add_table(rows=1, cols=len(head))
    _borders(t, st["line"])
    hdr = t.rows[0]
    _repeat_header(hdr)
    for i, hv in enumerate(head):
        _shade(hdr.cells[i], st["accent"])
        _cell_text(hdr.cells[i], hv, bold=True, color=st["head_fg"])
    for rv in rows:
        cells = t.add_row().cells
        for i, v in enumerate(rv[:len(head)]):
            _cell_text(cells[i], v)
    d.add_paragraph()


def build_docx(doc: Dict, style: str, upload_root: str) -> bytes:
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Mm, Pt, RGBColor

    from .ticket_reports import image_path

    st = STYLE.get(style, STYLE["pulse"])
    report = doc["report"]
    d = Document()
    sec = d.sections[0]
    sec.page_width, sec.page_height = Mm(210), Mm(297)
    sec.left_margin = sec.right_margin = Mm(18)
    sec.top_margin, sec.bottom_margin = Mm(16), Mm(16)
    base = d.styles["Normal"]
    base.font.name = "Calibri"
    base.font.size = Pt(10.5)
    base.font.color.rgb = RGBColor(*INK)
    width = sec.page_width - sec.left_margin - sec.right_margin

    title = "%s · %s" % (report.get("number", ""), report.get("title", "")) if report.get("title") else report.get("number", "")
    meta = " · ".join(x for x in (report.get("parent_name", ""), doc.get("made_at", "")) if x)
    if st["band"]:
        band = d.add_table(rows=1, cols=1)
        band.alignment = WD_TABLE_ALIGNMENT.CENTER
        cell = band.rows[0].cells[0]
        _shade(cell, st["band"])
        p = cell.paragraphs[0]
        if os.path.exists(LOGO):
            p.add_run().add_picture(LOGO, height=Mm(6))
        r = p.add_run("  pulse")
        r.bold, r.font.size = True, Pt(12)
        p2 = cell.add_paragraph()
        r = p2.add_run(title)
        r.bold, r.font.size = True, Pt(18)
        r.font.color.rgb = RGBColor(*INK)
        p3 = cell.add_paragraph()
        r = p3.add_run("%s · %s" % (st["label"], meta))
        r.font.size, r.font.color.rgb = Pt(9), RGBColor(*MUTE)
        d.add_paragraph()
    else:
        p = d.add_paragraph()
        r = p.add_run(st["label"])
        r.bold, r.font.size, r.font.color.rgb = True, Pt(8.5), RGBColor(83, 58, 253)
        if os.path.exists(LOGO):
            p.add_run("    ").add_picture(LOGO, height=Mm(6))
        p = d.add_paragraph()
        r = p.add_run(title)
        r.bold, r.font.size, r.font.color.rgb = True, Pt(18), RGBColor(*st["title"])
        p = d.add_paragraph()
        r = p.add_run(meta)
        r.font.size, r.font.color.rgb = Pt(9), RGBColor(*MUTE)
        _rule(p, st["accent"])

    for n, s in enumerate(doc["sections"], 1):
        h = d.add_paragraph()
        h.paragraph_format.space_before = Pt(14)
        h.paragraph_format.space_after = Pt(6)
        h.paragraph_format.keep_with_next = True
        r = h.add_run("%d   %s" % (n, s["title"]))
        r.bold, r.font.size = True, Pt(14)
        r.font.color.rgb = RGBColor(*(st["accent"] if style == "pulse" else st["title"]))
        if style == "formal":
            _rule(h, st["line"])
        for b in s["fields"]:
            if b["kind"] == "table":
                _docx_table_title(d, b["title"])
                _docx_table(d, st, b["head"], b["rows"])
                continue
            t = d.add_table(rows=0, cols=2)
            _borders(t, st["line"])
            t.columns[0].width, t.columns[1].width = int(width * 0.34), int(width * 0.66)
            for k, v in b["rows"]:
                row = t.add_row()
                _shade(row.cells[0], st["key_bg"])
                _cell_text(row.cells[0], k, bold=True, color=st["key_fg"])
                _cell_text(row.cells[1], v)
                row.cells[0].width, row.cells[1].width = int(width * 0.34), int(width * 0.66)
            d.add_paragraph()
        for p_ in s["paragraphs"]:
            if p_.get("title"):
                p = d.add_paragraph()
                p.paragraph_format.keep_with_next = True
                r = p.add_run(p_["title"])
                r.bold, r.font.size = True, Pt(11)
                r.font.color.rgb = RGBColor(*(st["accent"] if style == "pulse" else st["title"]))
            _md_docx(d, p_.get("text", ""))
        for im in s["images"]:
            path = image_path(upload_root, report, im)
            if not os.path.exists(path):
                continue
            w = width if im.get("width", "full") == "full" else int(width / 2)
            ratio = (im.get("h") or 1) / float(im.get("w") or 1)
            if w * ratio > Mm(170):
                w = int(Mm(170) / ratio)
            p = d.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.add_run().add_picture(path, width=w)
            if im.get("caption"):
                c = d.add_paragraph()
                c.alignment = WD_ALIGN_PARAGRAPH.CENTER
                r = c.add_run(im["caption"])
                r.italic, r.font.size, r.font.color.rgb = True, Pt(8.5), RGBColor(*MUTE)
        for tb in s["tables"]:
            if tb.get("title"):
                _docx_table_title(d, tb["title"])
            _docx_table(d, st, tb["head"], tb["rows"])
    foot = sec.footer.paragraphs[0]
    r = foot.add_run("Pulse · Ticket report %s" % report.get("number", ""))
    r.font.size, r.font.color.rgb = Pt(8), RGBColor(*MUTE)
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def _rule(paragraph, rgb) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    p_pr = paragraph._p.get_or_add_pPr()
    bdr = OxmlElement("w:pBdr")
    b = OxmlElement("w:bottom")
    b.set(qn("w:val"), "single")
    b.set(qn("w:sz"), "12")
    b.set(qn("w:space"), "4")
    b.set(qn("w:color"), _hex(rgb))
    bdr.append(b)
    p_pr.append(bdr)


def build(doc: Dict, kind: str, style: str, upload_root: str) -> bytes:
    return build_docx(doc, style, upload_root) if kind == "docx" else build_pdf(doc, style, upload_root)


