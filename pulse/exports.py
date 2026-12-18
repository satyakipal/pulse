"""Excel (.xlsx) exports of list views and the audit trail."""
import io
from typing import Iterable, List

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import timefmt
from .records import display_value
from .screens import ScreenRepository

HEAD_FILL = PatternFill("solid", fgColor="533AFD")
HEAD_FONT = Font(bold=True, color="FFFFFF")


def _local(dt):
    """Excel has no time zones: write the GST wall-clock time as a naive datetime."""
    local = timefmt.to_local(dt)
    return local.replace(tzinfo=None) if local else None


def _book(title: str, headers: List[str], rows: Iterable[list], meta: List[str], out=None):
    """Write the workbook row by row (openpyxl write-only mode), so memory stays flat even
    for a year of tickets. Returns bytes, or writes to the file object `out`."""
    from itertools import chain, islice

    from openpyxl.cell import WriteOnlyCell

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title[:31] or "Export")
    rows = iter(rows)
    head = list(islice(rows, 200))  # first rows decide the column widths
    widths = [len(h) for h in headers]
    for row in head:
        for i, value in enumerate(row[:len(widths)]):
            if hasattr(value, "strftime"):
                widths[i] = max(widths[i], 18)
            else:
                widths[i] = max(widths[i], min(len(str(value or "")), 60))
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w + 2
    head_row = len(meta) + 2
    ws.freeze_panes = "B%d" % (head_row + 1)
    for line in meta:
        ws.append([line])
    ws.append([])
    cells = []
    for h in headers:
        c = WriteOnlyCell(ws, value=h)
        c.fill, c.font, c.alignment = HEAD_FILL, HEAD_FONT, Alignment(vertical="center")
        cells.append(c)
    ws.append(cells)
    n = 0
    for row in chain(head, rows):
        out_row = []
        for value in row:
            if hasattr(value, "strftime"):
                c = WriteOnlyCell(ws, value=value)
                c.number_format = "dd-mmm-yyyy hh:mm"
                out_row.append(c)
            else:
                out_row.append(value)
        ws.append(out_row)
        n += 1
    ws.auto_filter.ref = "A%d:%s%d" % (head_row, get_column_letter(len(headers)), head_row + max(n, 1))
    if out is not None:
        wb.save(out)
        return None
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _cell(field: dict, value):
    if field["control"] == "file":
        from .records import file_metas

        return ", ".join(m.get("stored_name", "") for m in file_metas(value))
    if field["data_type"] == "boolean":
        return "Yes" if value else "No"
    if field["data_type"] in ("integer", "decimal") and value is not None:
        return value
    if field["data_type"] in ("date", "datetime") and value is not None and hasattr(value, "strftime"):
        return value.replace(tzinfo=None) if getattr(value, "tzinfo", None) else value
    return display_value(field, value)


def records_xlsx(screen: dict, records: Iterable[dict], range_label: str, generated_by: str,
                 app_name: str, count: int = None, out=None):
    fields = [f for f in ScreenRepository.fields(screen) if f["control"] != "auto_number"]
    tz = timefmt.label()
    headers = (["%s No" % screen["record_label"]] + [f["label"] for f in fields]
               + ["Comments", "Created (%s)" % tz, "Created by", "Updated (%s)" % tz, "Updated by"])
    if count is None:
        records = list(records)
        count = len(records)

    def rows():
        for r in records:
            data = r.get("data", {})
            yield ([r.get("number", "")] + [_cell(f, data.get(f["key"])) for f in fields]
                   + [len(r.get("comments") or []), _local(r.get("created_at")),
                      r.get("created_by", ""), _local(r.get("updated_at")), r.get("updated_by", "")])
    meta = ["%s · %s export" % (app_name, screen["name"]),
            "Time frame: %s · %d record%s" % (range_label, count, "" if count == 1 else "s"),
            "Generated %s by %s" % (timefmt.fmt(timefmt.now_local()), generated_by)]
    return _book(screen["record_label"] + "s", headers, rows(), meta, out)


def audit_xlsx(entries: Iterable[dict], range_label: str, generated_by: str, app_name: str,
               count: int = None, out=None):
    from .audit import ACTION_LABELS

    headers = ["Date (%s)" % timefmt.label(), "User", "Username", "Action", "Record No",
               "Ref ID", "Ref Type", "Record", "Screen", "Changes"]
    if count is None:
        entries = list(entries)
        count = len(entries)

    def rows():
        for a in entries:
            changes = "; ".join(
                "%s: %s%s" % (c.get("label", ""), (str(c["old"]) + " -> ") if c.get("old") else "",
                              c.get("new") if c.get("new") not in (None, "") else "(cleared)")
                for c in a.get("changes") or [])
            yield [_local(a.get("at")), a.get("user_name", ""), a.get("username", ""),
                   ACTION_LABELS.get(a.get("action"), a.get("action", "")), a.get("number", ""),
                   a.get("ref_id", ""), a.get("ref_type", ""), a.get("title", ""), a.get("screen_name", ""), changes]
    meta = ["%s · Audit trail export" % app_name,
            "Time frame: %s · %d entr%s" % (range_label, count, "y" if count == 1 else "ies"),
            "Generated %s by %s" % (timefmt.fmt(timefmt.now_local()), generated_by)]
    return _book("Audit trail", headers, rows(), meta, out)


def owned_xlsx(items: Iterable[dict], owner_name: str, range_label: str, app_name: str,
               count: int = None, out=None):
    """Records owned by one user, across screens: items are {rec, screen, title, status}."""
    tz = timefmt.label()
    headers = ["Record No", "Type", "Title", "Status", "Created (%s)" % tz, "Created by",
               "Updated (%s)" % tz, "Updated by"]
    if count is None:
        items = list(items)
        count = len(items)
    rows = ([i["rec"].get("number", ""), i["screen"]["name"], i["title"], i["status"],
             _local(i["rec"].get("created_at")), i["rec"].get("created_by", ""),
             _local(i["rec"].get("updated_at")), i["rec"].get("updated_by", "")] for i in items)
    meta = ["%s · Records owned by %s" % (app_name, owner_name),
            "Time frame: %s · %d record%s" % (range_label, count, "" if count == 1 else "s"),
            "Generated %s" % timefmt.fmt(timefmt.now_local())]
    return _book("My records", headers, rows, meta, out)
