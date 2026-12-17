"""PDF report of one record, with every field grouped by its tab."""
import os
import re
from datetime import datetime
from typing import Optional

from fpdf import FPDF
from fpdf.fonts import FontFace

from . import timefmt
from .records import display_value
from .screens import ScreenRepository

FONT_DIR = os.path.join(os.path.dirname(__file__), "static", "fonts", "ttf")

INK = (13, 37, 61)
MUTE = (100, 116, 141)
PRIMARY = (83, 58, 253)
HAIRLINE = (227, 232, 238)
SOFT = (246, 249, 252)
BRAND_STRIP = [(245, 233, 212), (255, 179, 122), (201, 182, 255), (83, 58, 253), (234, 34, 97)]


def _size(n: Optional[int]) -> str:
    if not n:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return ""


def _plain(text: str) -> str:
    """Markdown to readable plain text for the PDF."""
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text or "")
    text = re.sub(r"\*([^*]+)\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
    text = re.sub(r"^\s*#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*]\s+", u"• ", text, flags=re.M)
    return text.strip()


def _value(field: dict, value) -> str:
    if field["control"] == "file":
        from .records import file_metas

        lines = []
        for meta in file_metas(value):
            parts = [meta.get("stored_name") or meta.get("original_name", "")]
            extra = [p for p in (_size(meta.get("size")), meta.get("uploaded_by")) if p]
            if meta.get("uploaded_at"):
                extra.append(timefmt.fmt(meta["uploaded_at"]))
            if extra:
                parts.append(" · ".join(extra))
            lines.append("\n".join(parts))
        return "\n".join(lines) or u"—"
    if field["control"] == "markdown":
        return _plain(value) or u"—"
    if field["control"] == "table":
        from .records import table_rows

        cols = field.get("columns", [])
        lines = []
        for n, row in enumerate(table_rows(field, value), start=1):
            parts = ["%s: %s" % (c["label"], v) for c, v in zip(cols, row) if v]
            lines.append("%d. %s" % (n, " · ".join(parts)))
        return "\n".join(lines) or u"—"
    if field["data_type"] == "boolean":
        return "Yes" if value else "No"
    shown = display_value(field, value)
    return shown if shown != "" else u"—"


class _ReportPDF(FPDF):
    def __init__(self, title: str, number: str, app_name: str):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.report_title, self.number, self.app_name = title, number, app_name
        self.add_font("Inter", "", os.path.join(FONT_DIR, "Inter-Regular.ttf"))
        self.add_font("Inter", "B", os.path.join(FONT_DIR, "Inter-SemiBold.ttf"))
        self.set_margins(16, 16, 16)
        self.set_auto_page_break(True, margin=18)
        self.alias_nb_pages()

    def footer(self):
        self.set_y(-12)
        self.set_font("Inter", "", 8)
        self.set_text_color(*MUTE)
        self.cell(0, 5, "%s · %s" % (self.app_name, self.number), align="L")
        self.set_x(self.l_margin)
        self.cell(0, 5, "Page %d of {nb}" % self.page_no(), align="R")


def _section(pdf, width, title):
    if pdf.get_y() > pdf.h - 50:
        pdf.add_page()
    y = pdf.get_y()
    pdf.set_fill_color(*SOFT)
    pdf.rect(pdf.l_margin, y, width, 9, "F")
    pdf.set_fill_color(*PRIMARY)
    pdf.rect(pdf.l_margin, y, 1.2, 9, "F")
    pdf.set_xy(pdf.l_margin + 4, y)
    pdf.set_text_color(*INK)
    pdf.set_font("Inter", "B", 11)
    pdf.cell(width - 4, 9, title)
    pdf.ln(11)


def build_record_pdf(screen: dict, record: dict, app_name: str, generated_by: str,
                     tabs: Optional[set] = None, comments: bool = True,
                     audit: bool = True) -> bytes:
    """tabs: ids of the tabs to include (None = all). comments/audit add those sections."""
    label = screen["record_label"]
    pdf = _ReportPDF("%s Report" % label, record["number"], app_name)
    pdf.add_page()
    width = pdf.w - pdf.l_margin - pdf.r_margin

    # Header band
    pdf.set_fill_color(*PRIMARY)
    pdf.rect(0, 0, pdf.w, 34, "F")
    strip = pdf.w / len(BRAND_STRIP)
    for i, colour in enumerate(BRAND_STRIP):
        pdf.set_fill_color(*colour)
        pdf.rect(i * strip, 34, strip + 0.2, 2.2, "F")
    pdf.set_text_color(255, 255, 255)
    pdf.set_xy(16, 9)
    pdf.set_font("Inter", "", 9)
    pdf.cell(width, 5, "%s · %s" % (app_name, screen["name"]))
    pdf.set_xy(16, 15)
    pdf.set_font("Inter", "B", 18)
    pdf.cell(width * 0.6, 10, "%s Report" % label)
    pdf.set_xy(16 + width * 0.6, 15)
    pdf.set_font("Inter", "B", 14)
    pdf.cell(width * 0.4, 10, record["number"], align="R")
    pdf.set_xy(16, 25)
    pdf.set_font("Inter", "", 8)
    pdf.cell(width, 5, "Generated %s by %s" % (timefmt.fmt(timefmt.now_local()), generated_by))
    pdf.set_y(44)

    data = record.get("data", {})
    for n, tab in enumerate(ScreenRepository.tabs(screen), start=1):
        if tabs is not None and tab["id"] not in tabs:
            continue
        fields = ScreenRepository.fields(screen, tab["id"])
        if not fields:
            continue
        _section(pdf, width, "%d. %s" % (n, tab["name"]))

        pdf.set_font("Inter", "", 9.5)
        pdf.set_draw_color(*HAIRLINE)
        pdf.set_fill_color(255, 255, 255)
        with pdf.table(col_widths=(34, 66), first_row_as_headings=False, line_height=5.2,
                       cell_fill_color=(251, 252, 254), cell_fill_mode="ROWS",
                       borders_layout="HORIZONTAL_LINES", padding=(2, 2),
                       text_align=("LEFT", "LEFT")) as table:
            for f in fields:
                row = table.row()
                row.cell(f["label"], style=FontFace(color=MUTE))
                row.cell(_value(f, data.get(f["key"])), style=FontFace(color=INK))
        pdf.ln(6)

    if comments:
        notes = record.get("comments") or []
        _section(pdf, width, "Comments (%d)" % len(notes))
        if not notes:
            pdf.set_font("Inter", "", 9.5)
            pdf.set_text_color(*MUTE)
            pdf.cell(width, 6, "No comments yet.")
            pdf.ln(10)
        for c in notes:
            if pdf.get_y() > pdf.h - 35:
                pdf.add_page()
            pdf.set_font("Inter", "B", 9)
            pdf.set_text_color(*INK)
            pdf.cell(width * 0.6, 5, c.get("by_name") or c.get("by", ""))
            pdf.set_font("Inter", "", 8.5)
            pdf.set_text_color(*MUTE)
            pdf.cell(width * 0.4, 5, timefmt.fmt(c.get("at")), align="R")
            pdf.ln(5.5)
            pdf.set_font("Inter", "", 9.5)
            pdf.set_text_color(*INK)
            if c.get("text"):
                pdf.multi_cell(width, 5, c["text"])
            if c.get("file"):
                pdf.set_text_color(*MUTE)
                pdf.set_font("Inter", "", 8.5)
                pdf.multi_cell(width, 5, "Attachment: %s (%s)" % (c["file"]["stored_name"],
                                                                  _size(c["file"].get("size"))))
            pdf.set_draw_color(*HAIRLINE)
            pdf.line(pdf.l_margin, pdf.get_y() + 1.5, pdf.l_margin + width, pdf.get_y() + 1.5)
            pdf.ln(4)
        pdf.ln(4)

    if not audit:
        return bytes(pdf.output())
    _section(pdf, width, "Audit trail")
    pdf.set_font("Inter", "", 9)
    pdf.set_fill_color(255, 255, 255)
    with pdf.table(col_widths=(30, 20, 50), cell_fill_color=(255, 255, 255), cell_fill_mode="NONE", first_row_as_headings=True, line_height=5,
                   borders_layout="HORIZONTAL_LINES", padding=(1.5, 2),
                   headings_style=FontFace(emphasis="BOLD", color=MUTE, fill_color=(255, 255, 255))) as table:
        head = table.row()
        for h in ("When (%s)" % timefmt.label(), "By", "What"):
            head.cell(h)
        for h in record.get("history", []):
            row = table.row()
            row.cell(timefmt.fmt(h.get("at"), with_label=False))
            row.cell(h.get("by", ""))
            what = h.get("action", "")
            if h.get("fields"):
                names = {f["key"]: f["label"] for f in screen.get("fields", [])}
                what += ": " + ", ".join(names.get(k, k) for k in h["fields"])
            row.cell(what)
    return bytes(pdf.output())
