"""PDF of a final report from the Report builder: one landscape page (or more) per section,
same content as the HTML final, clean (no data-source lines, no coloured cells)."""
import os

from fpdf import FPDF
from fpdf.fonts import FontFace
from fpdf.enums import TableHeadingsDisplay

from . import report_builder as rb

FONT_DIR = os.path.join(os.path.dirname(__file__), "static", "fonts", "ttf")
NAVY = (45, 63, 92)
INK = (13, 37, 61)
MUTE = (91, 106, 125)
GOLD = (138, 109, 74)
LINE = (214, 220, 232)


def _rgb(hex_: str):
    h = hex_.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


SLIDE = (190.5, 338.67)


class _PDF(FPDF):
    def __init__(self, title: str):
        super().__init__(orientation="L", unit="mm", format=SLIDE)   # 16:9 slide, 13.33 x 7.5 in
        self.report_title = title
        regular, bold = os.path.join(FONT_DIR, "Inter-Regular.ttf"), os.path.join(FONT_DIR, "Inter-SemiBold.ttf")
        self.add_font("Inter", "", regular)
        self.add_font("Inter", "B", bold)
        self.add_font("Inter", "I", regular)
        self.add_font("Inter", "BI", bold)
        self.set_margins(12, 12, 12)
        self.set_auto_page_break(True, margin=14)
        self.alias_nb_pages()
        self.section_title = ""
        self.period_label = ""
        self.child_name = ""

    def header(self):
        self.set_font("Inter", "B", 17)
        self.set_text_color(*NAVY)
        self.cell(self.epw * 0.7, 9, self.section_title)
        self.set_font("Inter", "", 8)
        self.set_text_color(*MUTE)
        self.set_xy(self.l_margin + self.epw * 0.7, 12)
        self.multi_cell(self.epw * 0.3, 3.4, "\n".join(x for x in (self.child_name, self.report_title, self.period_label) if x), align="R")
        self.set_draw_color(*NAVY)
        self.set_line_width(0.6)
        self.line(self.l_margin, 23, self.w - self.r_margin, 23)
        self.set_line_width(0.2)
        self.set_y(27)

    def footer(self):
        pass   # no page numbers (user's choice)


def _kpis(pdf, kpis, prev_word):
    n = len(kpis)
    if not n:
        return
    gap = 4
    w = (pdf.epw - gap * (n - 1)) / n
    y = pdf.get_y()
    for i, k in enumerate(kpis):
        x = pdf.l_margin + i * (w + gap)
        pdf.set_draw_color(*NAVY)
        pdf.set_line_width(0.4)
        pdf.rect(x, y, w, 24)
        pdf.set_line_width(0.2)
        pdf.set_xy(x, y + 1.5)
        pdf.set_font("Inter", "B", 9)
        pdf.set_text_color(*INK)
        pdf.cell(w, 4.5, k["label"]["value"], align="C")
        pdf.set_xy(x, y + 6)
        pdf.set_font("Inter", "", 6.5)
        pdf.set_text_color(*MUTE)
        pdf.cell(w, 3.5, k["sub"]["value"], align="C")
        pdf.set_xy(x, y + 9.5)
        pdf.set_font("Inter", "B", 17)
        pdf.set_text_color(*GOLD)
        pdf.cell(w, 9, k["value"]["value"], align="C")
        pdf.set_xy(x, y + 19)
        pdf.set_font("Inter", "", 7)
        pdf.set_text_color(*MUTE)
        pdf.cell(w, 4, "%s: %s" % (prev_word, k["prev"]["value"]), align="C")
    pdf.set_y(y + 28)


def _table(pdf, head, rows, widths=None, totals=None, numeric_from=None, markdown_cols=(), width=None):
    pdf.set_font("Inter", "", 7.5)
    pdf.set_text_color(*INK)
    pdf.set_draw_color(*LINE)
    align = ["LEFT"] * len(head)
    if numeric_from is not None:
        align = ["LEFT"] * numeric_from + ["RIGHT"] * (len(head) - numeric_from)
    heading = FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=NAVY)
    kw = dict(col_widths=widths, repeat_headings=TableHeadingsDisplay.ON_TOP_OF_EVERY_PAGE, text_align=tuple(align), headings_style=heading, line_height=4.2,
              padding=1.4, borders_layout="ALL", markdown=bool(markdown_cols))
    if width:
        kw["width"] = width
        kw["align"] = "LEFT"
    with pdf.table(**kw) as t:
        r = t.row()
        for h in head:
            r.cell(str(h))
        for row in rows:
            r = t.row()
            for i, v in enumerate(row):
                txt = str(v)
                if markdown_cols:
                    txt = rb.md_pdf(txt) if i in markdown_cols else txt.replace("**", "").replace("--", "–").replace("__", "_")
                r.cell(txt)
        if totals:
            r = t.row(style=FontFace(emphasis="BOLD"))
            for v in totals:
                r.cell(str(v))
    pdf.ln(3)


def _chart(pdf, ch, x, y, w, h):
    series = [s for s in ch["series"] if not s.get("hidden")]
    periods = [p["value"] for p in ch["periods"]]
    if not series or not periods:
        return
    vals = [[rb._num(v["value"]) or 0 for v in s["values"]] for s in series]
    kind = ch.get("type", "grouped")
    top = max(([sum(v[i] for v in vals) for i in range(len(periods))] if kind == "stacked"
               else [x_ for v in vals for x_ in v]) + [1]) * 1.12
    # legend
    pdf.set_font("Inter", "", 7)
    lx = x
    for i, s in enumerate(series):
        pdf.set_fill_color(*_rgb(rb.SERIES[i % len(rb.SERIES)]))
        pdf.rect(lx, y, 2.6, 2.6, "F")
        pdf.set_xy(lx + 3.4, y - 0.8)
        pdf.set_text_color(*INK)
        label = s["name"]["value"]
        pdf.cell(pdf.get_string_width(label) + 2, 4, label)
        lx += pdf.get_string_width(label) + 9
    y += 6
    h -= 6
    base = y + h - 6
    ph = h - 10
    pdf.set_draw_color(201, 210, 227)
    pdf.line(x, base, x + w, base)
    gw = w / len(periods)

    def lab(v):
        n = rb._num(v)
        return "{:,}k".format(int(round(n / 1000.0))) if n and abs(n) >= 100000 else "{:,}".format(n or 0)

    for i, pl in enumerate(periods):
        pdf.set_xy(x + gw * i, base + 1)
        pdf.set_text_color(*MUTE)
        pdf.cell(gw, 4, pl, align="C")
    pdf.set_font("Inter", "", 6)
    if kind == "line":
        for si in range(len(series)):
            col = _rgb(rb.SERIES[si % len(rb.SERIES)])
            pdf.set_draw_color(*col)
            pdf.set_line_width(0.5)
            pts = [(x + gw * i + gw / 2, base - ph * vals[si][i] / top) for i in range(len(periods))]
            for a, b in zip(pts, pts[1:]):
                pdf.line(a[0], a[1], b[0], b[1])
            pdf.set_fill_color(*col)
            for i, (px, py) in enumerate(pts):
                pdf.circle(px, py, 0.9, "F") if hasattr(pdf, "circle") else pdf.ellipse(px - 0.9, py - 0.9, 1.8, 1.8, "F")
                if ch.get("show_values", True):
                    pdf.set_xy(px - 10, py - 4.5)
                    pdf.set_text_color(*INK)
                    pdf.cell(20, 3, lab(vals[si][i]), align="C")
        pdf.set_line_width(0.2)
        return
    n = len(series)
    bw = min(9.0, (gw * 0.72) / (1 if kind == "stacked" else n) - 0.6)
    for i in range(len(periods)):
        if kind == "stacked":
            bx = x + gw * i + (gw - bw) / 2
            acc = 0
            for si in range(n):
                v = vals[si][i]
                if v <= 0:
                    continue
                hh = ph * v / top
                pdf.set_fill_color(*_rgb(rb.SERIES[si % len(rb.SERIES)]))
                pdf.rect(bx, base - ph * acc / top - hh, bw, hh, "F")
                acc += v
            if ch.get("show_values", True):
                pdf.set_xy(bx - 6, base - ph * acc / top - 4)
                pdf.set_text_color(*INK)
                pdf.cell(bw + 12, 3, lab(acc), align="C")
        else:
            x0 = x + gw * i + (gw - (bw + 0.6) * n) / 2
            for si in range(n):
                v = vals[si][i]
                hh = max(0.3, ph * v / top)
                bx = x0 + si * (bw + 0.6)
                pdf.set_fill_color(*_rgb(rb.SERIES[si % len(rb.SERIES)]))
                pdf.rect(bx, base - hh, bw, hh, "F")
                if ch.get("show_values", True):
                    pdf.set_xy(bx - 6, base - hh - 3.6)
                    pdf.set_text_color(*INK)
                    pdf.cell(bw + 12, 3, lab(v), align="C")


def _width(rows, j):
    """Relative column width from the average length of its cells."""
    lens = [len(r["cells"][j]["value"]) for r in rows if j < len(r["cells"])]
    avg = sum(lens) / len(lens) if lens else 10
    return max(1.0, min(4.0, avg / 14.0))


def _grid(pdf, t, rows):
    """Status grid: the status word with a small coloured dot drawn before it, white cells."""
    k = t.get("status_from", 1)
    head = [h["value"] for h in t["head"]]
    widths = [1.6] * k + [1.0] * (len(head) - k)
    total = sum(widths)
    colw = [pdf.epw * w / total for w in widths]
    x0 = pdf.l_margin

    def heading():
        pdf.set_font("Inter", "B", 7.5)
        pdf.set_fill_color(*NAVY)
        pdf.set_text_color(255, 255, 255)
        pdf.set_draw_color(*NAVY)
        pdf.set_x(x0)
        for i, h in enumerate(head):
            pdf.cell(colw[i], 6.5, h, border=1, fill=True, align="C" if i >= k else "L")
        pdf.ln(6.5)
        pdf.set_font("Inter", "", 7.5)
        pdf.set_draw_color(*LINE)

    heading()
    if not rows:
        pdf.set_text_color(*MUTE)
        pdf.cell(pdf.epw, 6, "No rows.", border=1, new_x="LMARGIN", new_y="NEXT")
    for r in rows:
        if pdf.get_y() > pdf.h - pdf.b_margin - 7:
            pdf.add_page()
            heading()       # the header row again on every page
        y = pdf.get_y()
        pdf.set_x(x0)
        for i, c in enumerate(r["cells"]):
            v = c["value"]
            pdf.set_text_color(*INK)
            if i < k:
                pdf.cell(colw[i], 6, v, border=1)
                continue
            cx = pdf.get_x()
            pdf.cell(colw[i], 6, "", border=1)
            tw = pdf.get_string_width(v)
            start = cx + (colw[i] - tw - 3.2) / 2
            pdf.set_fill_color(*_rgb(rb.state_colour(t, v)))
            pdf.ellipse(start, y + 2.1, 1.8, 1.8, "F")
            pdf.set_xy(start + 3.2, y)
            pdf.cell(tw + 0.5, 6, v)
            pdf.set_xy(cx + colw[i], y)
        pdf.ln(6)
    pdf.ln(3)


def build_pdf(report: dict, app_name: str = "Pulse") -> bytes:
    p = rb.stored_period(report)
    pdf = _PDF(report["title"])
    pdf.period_label = "" if p["label"] in report["title"] else p["label"]
    prev_word = {"monthly": "Previous month", "weekly": "Previous week"}.get(report["kind"], "Previous period")
    secs = [s for s in report["sections"] if not s.get("hidden")]
    if not secs:
        pdf.section_title = report["title"]
        pdf.add_page()
        pdf.set_font("Inter", "", 11)
        pdf.cell(0, 8, "This report has no sections.")
    for s in secs:
        c = s.get("content") or {}
        pdf.section_title = s["title"]["value"]
        pdf.child_name = s.get("child_name", "")
        pdf.add_page()
        _kpis(pdf, [k for k in c.get("kpis", []) if not k.get("hidden")], prev_word)
        tb = c.get("tables") or {}
        small = [n for n, t in tb.items() if rb.table_kind(n, t) == "small"]
        if small:
            gap = 5
            w = (pdf.epw - gap * (len(small) - 1)) / len(small)
            y0 = pdf.get_y()
            bottoms = []
            for i, n in enumerate(small):
                t = tb[n]
                rows = [[c_["value"] for c_ in r["cells"]] for r in t["rows"] if not r.get("hidden")]
                pdf.set_xy(pdf.l_margin + i * (w + gap), y0)
                pdf.set_font("Inter", "B", 9)
                pdf.set_text_color(*INK)
                pdf.cell(w, 5, t["title"]["value"], align="C")
                pdf.set_xy(pdf.l_margin + i * (w + gap), y0 + 6)
                ncol = len(t["head"])
                widths = [3] + [1] * (ncol - 1) if ncol > 1 else None
                saved = pdf.l_margin
                pdf.set_left_margin(pdf.l_margin + i * (w + gap))
                _table(pdf, [h["value"] for h in t["head"]], rows or [["None in this period."] + [""] * (ncol - 1)],
                       widths=widths, totals=rb.totals_row(t) if t.get("totals") and rows else None,
                       numeric_from=1, width=w)
                pdf.set_left_margin(saved)
                bottoms.append(pdf.get_y())
            pdf.set_y(max(bottoms))
        for n, t in tb.items():
            kind = rb.table_kind(n, t)
            if kind == "small":
                continue
            if t["title"]["value"]:
                pdf.set_font("Inter", "B", 10)
                pdf.set_text_color(*NAVY)
                pdf.cell(0, 6, t["title"]["value"], new_x="LMARGIN", new_y="NEXT")
            rows_ = [r for r in t["rows"] if not r.get("hidden")]
            if kind == "grid":
                _grid(pdf, t, rows_)
                continue
            notes = rb.table_notes(n, t)
            head = ["#"] + [h["value"] for h in t["head"]] + (["Notes"] if notes else [])
            rows = [[str(i)] + [c_["value"] for c_ in r["cells"]] + ([r.get("note") or ""] if notes else [])
                    for i, r in enumerate(rows_, 1)]
            ncol = len(head)
            widths = [0.4] + [_width(rows_, j) for j in range(len(t["head"]))] + ([4.2] if notes else [])
            _table(pdf, head, rows or [[""] + ["None in this period."] + [""] * (ncol - 2)], widths=widths,
                   markdown_cols=(ncol - 1,) if notes else ())
        ch = c.get("chart")
        if ch:
            y = pdf.get_y()
            notes = (s.get("notes") or "").strip()
            cw = pdf.epw * (0.56 if notes else 1.0)
            pdf.set_font("Inter", "B", 10)
            pdf.set_text_color(*NAVY)
            pdf.cell(cw, 6, ch["title"]["value"], new_x="LMARGIN", new_y="NEXT")
            if ch.get("type") == "table":
                saved_w = cw
                _table(pdf, [""] + [x["value"] for x in ch["periods"]],
                       [[sr["name"]["value"]] + [v["value"] for v in sr["values"]] for sr in ch["series"] if not sr.get("hidden")],
                       numeric_from=1, width=saved_w)
                end = pdf.get_y()
            else:
                hgt = max(60, pdf.h - pdf.b_margin - pdf.get_y() - 4)
                _chart(pdf, ch, pdf.l_margin, pdf.get_y() + 1, cw, min(hgt, 110))
                end = pdf.get_y() + min(hgt, 110)
            if notes:
                pdf.set_xy(pdf.l_margin + cw + 8, y)
                pdf.set_font("Inter", "B", 10)
                pdf.set_text_color(*NAVY)
                pdf.cell(pdf.epw - cw - 8, 6, s.get("notes_title") or "Highlights")
                pdf.set_xy(pdf.l_margin + cw + 8, y + 7)
                pdf.set_font("Inter", "", 9)
                pdf.set_text_color(*INK)
                pdf.multi_cell(pdf.epw - cw - 8, 4.6, rb.md_pdf(notes), markdown=True)
                end = max(end, pdf.get_y())
            pdf.set_y(end + 3)
        elif (s.get("notes") or "").strip():
            if s["type"] != "text" and s.get("notes_title"):
                pdf.set_font("Inter", "B", 10)
                pdf.set_text_color(*NAVY)
                pdf.cell(0, 6, s["notes_title"], new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Inter", "", 9.5)
            pdf.set_text_color(*INK)
            pdf.multi_cell(0, 5, rb.md_pdf(s["notes"]), markdown=True)
    return bytes(pdf.output())
