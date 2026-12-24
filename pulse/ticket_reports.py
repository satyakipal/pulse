"""Tools > Ticket reports: a Word / PDF report about ONE ticket (an incident, a component change, …),
written section by section.

Every section has the same parts, printed in this order: a name (in Pulse) and a title (printed),
fields of the ticket (current values, as a two-column table; a field that is itself a table prints
as a table with the columns picked for it), paragraphs (each with a title,
Markdown text), images (pasted or uploaded, each with a caption) and tables (from CSV files).
A section is marked complete on its own; the report can be marked complete once every section is.
One report per ticket. A report's structure can be saved as a template for the next ticket of
the same type.

Collections: ticket_reports, tr_templates. Images: <upload root>/_reports/<report id>/.
"""
import csv
import io
import os
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from pymongo import ReturnDocument

from . import timefmt
from .screens import ScreenRepository
from .util import new_id, oid, utcnow

STATES = {"todo": "Not started", "working": "In progress", "complete": "Complete"}
STYLES = [("pulse", "Pulse"), ("formal", "Formal")]
KINDS = [("pdf", "PDF"), ("docx", "Word (.docx)")]
BUILTIN = [("_number", "Ticket number"), ("_created", "Date created"), ("_owner", "Owner")]
MAX_SECTIONS = 40
MAX_IMAGES = 30
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_ROWS = 500
MAX_CSV_COLS = 20
IMAGE_TYPES = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG", "gif": "GIF", "webp": "WEBP", "bmp": "BMP"}


class ReportError(ValueError):
    pass


# ------------------------------------------------------------------ tickets and their fields
def ticket_types(db) -> List[dict]:
    """Parent menus with screens, in menu order."""
    from .menus import MenuRepository
    from .report_builder import screens_of

    return [p for p in MenuRepository(db).parents() if p.get("active", True) and screens_of(db, p["_id"])]


def find_ticket(db, parent_id: str, text: str) -> Optional[dict]:
    """A ticket of this type by its number or an ID-like field (Ref ID …), case ignored."""
    from .indexing import norm_key
    from .report_builder import screens_of

    key = norm_key((text or "").strip())
    if not key:
        return None
    ids = [s["_id"] for s in screens_of(db, oid(parent_id))]
    q = {"screen_id": {"$in": ids}, "deleted": {"$ne": True}}
    raw = (text or "").strip()
    return (db.records.find_one(dict(q, keys=key))
            or db.records.find_one(dict(q, number=raw))
            or db.records.find_one(dict(q, number=raw.upper()))
            or db.records.find_one(dict(q, number={"$regex": "^%s$" % re.escape(raw), "$options": "i"})))


def ticket_title(screen: dict, record: dict) -> str:
    from .audit import record_title

    return record_title(screen, record) if screen else ""


def ticket_screen(db, record: Optional[dict], parent_id: str = "") -> Optional[dict]:
    """Every active field the ticket type has, read live from Portal Management: the ticket's own
    screen first, then any other screen under the same parent menu (a field added there shows up
    too). Nothing is listed by hand."""
    from .report_builder import screens_of

    own = db.screens.find_one({"_id": record.get("screen_id")}) if record else None
    if not parent_id and own:
        menu = db.menus.find_one({"screen_id": own["_id"], "parent_id": {"$ne": None}}) or {}
        parent_id = str(menu.get("parent_id") or "")
    others = screens_of(db, oid(parent_id)) if parent_id else []
    screens = ([own] if own else []) + [s for s in others if not own or s["_id"] != own["_id"]]
    if not screens:
        return None
    fields, seen = [], set()
    for n, s in enumerate(screens):
        for f in ScreenRepository.fields(s):
            if f["key"] not in seen:
                seen.add(f["key"])
                fields.append(dict(f, tab_id=f["tab_id"] if n == 0 else "_other"))
    return dict(screens[0], fields=fields)


def field_choices(screen: Optional[dict]) -> List[Tuple[str, str]]:
    """Every field a section can show (all field types), A to Z, then ticket number, date created
    and owner. Pass ticket_screen(...) so fields of every screen of the ticket type are included."""
    fields = [(f["key"], f["label"]) for f in (ScreenRepository.fields(screen) if screen else [])]
    return sorted(fields, key=lambda kv: kv[1].lower()) + BUILTIN


def field_value(screen: Optional[dict], record: dict, key: str) -> str:
    from .records import display_value, user_directory

    if key == "_number":
        return record.get("number", "")
    if key == "_created":
        return timefmt.fmt(record.get("created_at"), "%d %b %Y %I:%M %p", with_label=False)
    if key == "_owner":
        u = record.get("owner") or record.get("created_by") or ""
        return (user_directory().get(u) or {}).get("name", u)
    f = next((x for x in ScreenRepository.fields(screen) if x["key"] == key), None) if screen else None
    if not f:
        return ""
    v = (record.get("data") or {}).get(key)
    if isinstance(v, datetime):
        return v.strftime("%d %b %Y %I:%M %p" if f.get("data_type") == "datetime" else "%d %b %Y")
    return display_value(f, v)


def field_rows(db, report: dict, sec: Dict, with_keys: bool = False) -> List[Tuple]:
    """(label, value) for the section's fields, from the ticket as it is now; (key, label, value) with_keys."""
    record = db.records.find_one({"_id": oid(report["record_id"])}) or {}
    screen = ticket_screen(db, record, report.get("parent_id", "")) if record else None
    labels = dict(field_choices(screen))
    rows = [(k, labels[k], field_value(screen, record, k)) for k in sec.get("fields", []) if k in labels]
    return rows if with_keys else [r[1:] for r in rows]


def table_fields(screen: Optional[dict]) -> Dict[str, dict]:
    """The ticket type's fields that are tables themselves, by key."""
    return {f["key"]: f for f in (ScreenRepository.fields(screen) if screen else [])
            if f["control"] == "table" and f.get("columns")}


def picked_columns(sec: Dict, field: dict) -> List[dict]:
    """The columns a table field prints, in the section's order. Nothing picked (or every picked
    column is gone from the field) = all of them, so columns added later show too."""
    by_key = {c["key"]: c for c in field["columns"]}
    return [by_key[k] for k in (sec.get("table_cols") or {}).get(field["key"], []) if k in by_key] or field["columns"]


def field_blocks(db, report: dict, sec: Dict) -> List[Dict]:
    """The section's fields as printed, in the chosen order: runs of (label, value) rows, with
    table fields that have data as tables of their own in between."""
    from .records import table_rows

    record = db.records.find_one({"_id": oid(report["record_id"])}) or {}
    tables = table_fields(ticket_screen(db, record, report.get("parent_id", ""))) if record else {}
    labels_values = field_rows(db, report, sec, with_keys=True)
    out: List[Dict] = []
    for key, label, value in labels_values:
        rows = []
        if key in tables:
            cols = picked_columns(sec, tables[key])
            rows = table_rows(dict(tables[key], columns=cols), (record.get("data") or {}).get(key))
        if rows:
            out.append({"kind": "table", "title": label, "head": [c["label"] for c in cols], "rows": rows})
        elif out and out[-1]["kind"] == "rows":
            out[-1]["rows"].append((label, value))
        else:
            out.append({"kind": "rows", "rows": [(label, value)]})
    return out


# ------------------------------------------------------------------ reports
def _section(name: str, title: str) -> Dict:
    return {"id": new_id(), "name": name.strip()[:120] or "Section", "title": title.strip()[:200],
            "fields": [], "paragraphs": [], "images": [], "tables": [], "state": "todo", "rev": 0,
            "edited_by": "", "edited_at": None}


def get(db, report_id) -> Optional[dict]:
    return db.ticket_reports.find_one({"_id": oid(report_id) if isinstance(report_id, str) else report_id})


def for_ticket(db, record_id) -> Optional[dict]:
    return db.ticket_reports.find_one({"record_id": str(record_id)})


def section(report: dict, sid: str) -> Optional[Dict]:
    return next((s for s in report.get("sections", []) if s["id"] == sid), None)


def create(db, parent: dict, record: dict, by: str, template_id: str = "") -> dict:
    """The ticket's report; an existing one is returned with "existing": True (one per ticket)."""
    from pymongo.errors import DuplicateKeyError

    old = for_ticket(db, record["_id"])
    if old:
        old["existing"] = True
        return old
    screen = ticket_screen(db, record, str(parent["_id"]))
    secs = []
    tpl = get_template(db, template_id) if template_id else None
    if tpl:
        if tpl.get("parent_id") != str(parent["_id"]):
            raise ReportError("That template is for another ticket type.")
        secs = from_template(tpl, screen)
    now = utcnow()
    doc = {"parent_id": str(parent["_id"]), "parent_name": parent.get("name", ""), "record_id": str(record["_id"]),
           "screen_id": str(record.get("screen_id")), "number": record.get("number", ""),
           "title": ticket_title(screen, record), "state": "draft", "sections": secs,
           "template": tpl["name"] if tpl else "", "created_by": by, "created_at": now, "updated_by": by,
           "updated_at": now}
    try:
        doc["_id"] = db.ticket_reports.insert_one(doc).inserted_id
    except DuplicateKeyError:
        old = for_ticket(db, record["_id"])
        old["existing"] = True
        return old
    return doc


def _touch(db, report: dict, by: str, extra: Optional[Dict] = None) -> None:
    db.ticket_reports.update_one({"_id": report["_id"]}, {"$set": dict(extra or {}, updated_by=by, updated_at=utcnow())})


def add_section(db, report: dict, name: str, title: str, by: str) -> Dict:
    if not (name or "").strip():
        raise ReportError("Give the section a name.")
    if len(report.get("sections", [])) >= MAX_SECTIONS:
        raise ReportError("A report can have %d sections at most." % MAX_SECTIONS)
    sec = _section(name, title or name)
    db.ticket_reports.update_one({"_id": report["_id"]}, {"$push": {"sections": sec},
                                                          "$set": {"updated_by": by, "updated_at": utcnow(),
                                                                   "state": "draft"}})
    report.setdefault("sections", []).append(sec)
    report["state"] = "draft"
    return sec


def remove_section(db, report: dict, sid: str, by: str, upload_root: str = "") -> None:
    sec = section(report, sid)
    db.ticket_reports.update_one({"_id": report["_id"]}, {"$pull": {"sections": {"id": sid}},
                                                          "$set": {"updated_by": by, "updated_at": utcnow()}})
    report["sections"] = [x for x in report["sections"] if x["id"] != sid]
    for im in (sec or {}).get("images", []):
        _unlink(upload_root, report, im)


def move_section(db, report: dict, sid: str, step: int, by: str) -> None:
    ids = [x["id"] for x in report["sections"]]
    if sid not in ids:
        return
    i = ids.index(sid)
    j = max(0, min(len(ids) - 1, i + step))
    if i == j:
        return
    secs = report["sections"]
    secs[i], secs[j] = secs[j], secs[i]
    # the order only: each section keeps the version stored now
    order = [x["id"] for x in secs]
    cur = get(db, report["_id"])
    by_id = {x["id"]: x for x in cur["sections"]}
    db.ticket_reports.update_one({"_id": report["_id"]},
                                 {"$set": {"sections": [by_id[k] for k in order if k in by_id]
                                           + [x for x in cur["sections"] if x["id"] not in order],
                                           "updated_by": by, "updated_at": utcnow()}})


def store_section(db, report: dict, sec: Dict, by: str, expect_rev: Optional[int] = None,
                  state: Optional[str] = None) -> Dict:
    """Save one section. Refused when someone else saved it in between (expect_rev)."""
    cur = expect_rev if expect_rev is not None else sec.get("rev", 0)
    sec["rev"] = cur + 1
    sec["edited_by"], sec["edited_at"] = by, utcnow()
    sec["state"] = state or ("working" if sec.get("state") != "complete" else "complete")
    sets = {"sections.$": sec, "updated_by": by, "updated_at": utcnow()}
    if sec["state"] != "complete":
        sets["state"] = "draft"
        report["state"] = "draft"
    res = db.ticket_reports.update_one({"_id": report["_id"], "sections": {"$elemMatch": {"id": sec["id"], "rev": cur}}},
                                       {"$set": sets})
    if not res.matched_count:
        sec["rev"] = cur
        raise ReportError("Someone else saved this section while you were editing. Your changes were not saved: "
                          "open it again to see the latest version.")
    return sec


def progress(report: dict) -> Dict:
    secs = report.get("sections", [])
    done = sum(1 for s in secs if s.get("state") == "complete")
    return {"total": len(secs), "complete": done}


def can_delete(report: dict, user) -> bool:
    """Draft reports: anyone who can write ticket reports. Complete ones: only a Super Admin."""
    from .rbac import is_super_admin

    return report.get("state") != "complete" or is_super_admin(user)


def report_state(report: dict) -> str:
    if report.get("state") == "complete":
        return "complete"
    return "working" if report.get("sections") else "todo"


def mark_report(db, report: dict, complete: bool, by: str) -> None:
    if complete:
        pg = progress(report)
        if not pg["total"]:
            raise ReportError("Add a section first.")
        if pg["complete"] < pg["total"]:
            raise ReportError("Mark every section complete first (%d of %d are)." % (pg["complete"], pg["total"]))
    report["state"] = "complete" if complete else "draft"
    _touch(db, report, by, {"state": report["state"], "completed_by": by if complete else "",
                            "completed_at": utcnow() if complete else None})


def delete(db, report: dict, upload_root: str = "") -> None:
    import shutil

    db.ticket_reports.delete_one({"_id": report["_id"]})
    if upload_root:
        shutil.rmtree(os.path.join(upload_root, "_reports", str(report["_id"])), ignore_errors=True)


def list_reports(db, q: str = "", parent_id: str = "", state: str = "", limit: int = 300,
                 since=None, until=None) -> List[dict]:
    query: Dict = {}
    if since is not None and until is not None:
        query["updated_at"] = {"$gte": since, "$lt": until}
    if parent_id:
        query["parent_id"] = parent_id
    if state == "complete":
        query["state"] = "complete"
    elif state == "draft":
        query["state"] = {"$ne": "complete"}
    if q.strip():
        rx = re.compile(re.escape(q.strip()), re.I)
        query["$or"] = [{"number": rx}, {"title": rx}]
    return list(db.ticket_reports.find(query).sort("updated_at", -1).limit(limit))


def ensure_indexes(db) -> None:
    db.ticket_reports.create_index("record_id", unique=True, name="u_record")
    db.ticket_reports.create_index([("updated_at", -1)], name="updated")


# ------------------------------------------------------------------ editing a section from its form
def apply_form(sec: Dict, form, choices: List[Tuple[str, str]], tables: Optional[Dict[str, dict]] = None) -> None:
    if "name" in form:
        sec["name"] = (form.get("name") or "").strip()[:120] or sec["name"]
    if "title" in form:
        sec["title"] = (form.get("title") or "").strip()[:200]
    if "fields_shown" in form:
        allowed = [k for k, _ in choices]
        picked = set(form.getlist("fields"))
        order = [k for k in (form.get("fields_order") or "").split(",") if k in picked]
        sec["fields"] = list(dict.fromkeys(order + [k for k in sec.get("fields", []) if k in picked]
                                           + [k for k in allowed if k in picked]))
    for key, f in (tables or {}).items():
        if "tc_%s_shown" % key in form:         # ticked columns arrive in the order shown on the page
            every = [c["key"] for c in f["columns"]]
            cols = [k for k in dict.fromkeys(form.getlist("tc_" + key)) if k in every]
            saved = sec.setdefault("table_cols", {})
            if cols == every:
                saved.pop(key, None)
            elif cols:                          # none ticked: keep what was there
                saved[key] = cols
    for p in sec.get("paragraphs", []):
        pre = "p_%s_" % p["id"]
        if pre + "title" in form:
            p["title"] = (form.get(pre + "title") or "").strip()[:200]
        if pre + "text" in form:
            p["text"] = (form.get(pre + "text") or "")[:30000]
    for im in sec.get("images", []):
        pre = "i_%s_" % im["id"]
        if pre + "caption" in form:
            im["caption"] = (form.get(pre + "caption") or "").strip()[:300]
        if form.get(pre + "width") in ("full", "half"):
            im["width"] = form.get(pre + "width")
    for t in sec.get("tables", []):
        if "t_%s_title" % t["id"] in form:
            t["title"] = (form.get("t_%s_title" % t["id"]) or "").strip()[:200]
        if t.get("head") and "cc_%s_shown" % t["id"] in form:
            every = [str(i) for i in range(len(t["head"]))]
            cols = [int(i) for i in dict.fromkeys(form.getlist("cc_%s" % t["id"])) if i in every]
            if cols:
                t["cols"] = [] if cols == list(range(len(every))) else cols


def add_paragraph(sec: Dict) -> Dict:
    p = {"id": new_id(), "title": "", "text": ""}
    sec.setdefault("paragraphs", []).append(p)
    return p


def _remove(items: List[Dict], item_id: str) -> Optional[Dict]:
    hit = next((x for x in items if x["id"] == item_id), None)
    if hit:
        items.remove(hit)
    return hit


def move_item(items: List[Dict], item_id: str, step: int) -> None:
    ids = [x["id"] for x in items]
    if item_id in ids:
        i = ids.index(item_id)
        j = max(0, min(len(items) - 1, i + step))
        items[i], items[j] = items[j], items[i]


# ------------------------------------------------------------------ images
def image_dir(upload_root: str, report: dict) -> str:
    return os.path.join(upload_root, "_reports", str(report["_id"]))


def image_path(upload_root: str, report: dict, im: Dict) -> str:
    return os.path.join(image_dir(upload_root, report), os.path.basename(im["file"]))


def _unlink(upload_root: str, report: dict, im: Dict) -> None:
    if upload_root:
        try:
            os.remove(image_path(upload_root, report, im))
        except OSError:
            pass


def add_image(upload_root: str, report: dict, sec: Dict, filename: str, data: bytes) -> Dict:
    """Store a pasted / uploaded image as PNG or JPEG (what Word and PDF both take)."""
    from PIL import Image

    if len(sec.get("images", [])) >= MAX_IMAGES:
        raise ReportError("A section can have %d images at most." % MAX_IMAGES)
    if not data:
        raise ReportError("The image is empty.")
    if len(data) > MAX_IMAGE_BYTES:
        raise ReportError("Images can be %d MB at most." % (MAX_IMAGE_BYTES // (1024 * 1024)))
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        raise ReportError("“%s” is not an image Pulse can read (PNG, JPEG, GIF, WebP, BMP)." % (filename or "The file"))
    iid = new_id()
    keep_jpeg = img.format == "JPEG"
    if not keep_jpeg and img.mode not in ("RGB", "RGBA", "L", "LA"):
        img = img.convert("RGBA")
    if keep_jpeg and img.mode != "RGB":
        img = img.convert("RGB")
    name = "%s.%s" % (iid, "jpg" if keep_jpeg else "png")
    os.makedirs(image_dir(upload_root, report), exist_ok=True)
    out = os.path.join(image_dir(upload_root, report), name)
    if keep_jpeg:
        img.save(out, "JPEG", quality=92)
    else:
        img.save(out, "PNG")
    im = {"id": iid, "file": name, "caption": "", "width": "full", "w": img.size[0], "h": img.size[1],
          "source": (filename or "pasted image")[:160]}
    sec.setdefault("images", []).append(im)
    return im


def remove_image(upload_root: str, report: dict, sec: Dict, image_id: str) -> None:
    im = _remove(sec.get("images", []), image_id)
    if im:
        _unlink(upload_root, report, im)


# ------------------------------------------------------------------ tables from CSV
def parse_csv(data: bytes) -> Tuple[List[str], List[List[str]]]:
    if not data:
        raise ReportError("The CSV file is empty.")
    if len(data) > MAX_CSV_BYTES:
        raise ReportError("CSV files can be 2 MB at most.")
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    counts = {d: first.count(d) for d in ",;\t|"}
    delim = max(counts, key=lambda d: counts[d]) if any(counts.values()) else ","
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)
            if any(c.strip() for c in r)]
    if not rows:
        raise ReportError("The CSV file has no rows.")
    width = min(MAX_CSV_COLS, max(len(r) for r in rows))
    rows = [(r + [""] * width)[:width] for r in rows]
    head, body = rows[0], rows[1:]
    if len(body) > MAX_CSV_ROWS:
        raise ReportError("CSV tables can have %d rows at most (this one has %d)." % (MAX_CSV_ROWS, len(body)))
    return head, body


def csv_columns(t: Dict) -> List[int]:
    """Positions of the CSV columns that print, in order (none picked = all, as in the file)."""
    return [i for i in t.get("cols") or [] if i < len(t["head"])] or list(range(len(t["head"])))


def csv_printed(t: Dict) -> Dict:
    idx = csv_columns(t)
    return dict(t, head=[t["head"][i] for i in idx], rows=[[r[i] for i in idx] for r in t["rows"]])


def add_table(sec: Dict, title: str, filename: str, data: bytes) -> Dict:
    head, rows = parse_csv(data)
    t = {"id": new_id(), "title": (title or "").strip()[:200], "head": head, "rows": rows, "file": (filename or "")[:160]}
    sec.setdefault("tables", []).append(t)
    return t


def replace_table(sec: Dict, table_id: str, filename: str, data: bytes) -> Dict:
    t = next((x for x in sec.get("tables", []) if x["id"] == table_id), None)
    if not t:
        raise ReportError("That table is no longer in this section.")
    old, cols = t.get("head") or [], t.get("cols") or []
    head, rows = parse_csv(data)
    if head != old:                 # another layout: find the picked columns again by their header
        want = [old[i] for i in cols if i < len(old)] if old else t.get("want") or []
        t["cols"] = list(dict.fromkeys(head.index(h) for h in want if h in head))
    t["head"], t["rows"] = head, rows
    t["file"] = (filename or "")[:160]
    return t


# ------------------------------------------------------------------ templates
def templates_for(db, parent_id: str) -> List[dict]:
    return list(db.tr_templates.find({"parent_id": str(parent_id)}).sort("name_lower", 1))


def get_template(db, template_id) -> Optional[dict]:
    try:
        return db.tr_templates.find_one({"_id": oid(template_id)})
    except Exception:
        return None


def save_template(db, report: dict, name: str, by: str) -> Tuple[dict, bool]:
    """The report's structure: sections (name, title, fields), paragraph titles, table titles and
    the columns picked for tables (CSV columns by their header).
    Text, images and CSV data are not kept. A template with the same name is replaced."""
    name = (name or "").strip()[:120]
    if not name:
        raise ReportError("Give the template a name.")
    if not report.get("sections"):
        raise ReportError("Add a section first: the template keeps the report's sections.")
    secs = [{"name": s["name"], "title": s.get("title", ""), "fields": list(s.get("fields", [])),
             "paragraphs": [p.get("title", "") for p in s.get("paragraphs", [])],
             "table_cols": dict(s.get("table_cols") or {}),
             "tables": [t.get("title", "") for t in s.get("tables", [])],
             "csv_cols": [[t["head"][i] for i in csv_columns(t)] if t.get("cols") and t.get("head")
                          else t.get("want") or [] for t in s.get("tables", [])]} for s in report["sections"]]
    q = {"parent_id": report["parent_id"], "name_lower": name.lower()}
    old = db.tr_templates.find_one(q)
    doc = db.tr_templates.find_one_and_update(
        q, {"$set": {"name": name, "sections": secs, "by": by, "at": utcnow()}},
        upsert=True, return_document=ReturnDocument.AFTER)
    return doc, bool(old)


def delete_template(db, template_id) -> None:
    db.tr_templates.delete_one({"_id": oid(template_id)})


def from_template(tpl: dict, screen: Optional[dict]) -> List[Dict]:
    allowed = {k for k, _ in field_choices(screen)}
    out = []
    for x in tpl.get("sections", []):
        s = _section(x.get("name", ""), x.get("title", ""))
        s["fields"] = [k for k in x.get("fields", []) if k in allowed]
        s["paragraphs"] = [{"id": new_id(), "title": t, "text": ""} for t in x.get("paragraphs", [])]
        s["table_cols"] = dict(x.get("table_cols") or {})
        want = x.get("csv_cols") or []
        s["tables"] = [{"id": new_id(), "title": t, "head": [], "rows": [], "file": "",
                        "want": want[i] if i < len(want) else []} for i, t in enumerate(x.get("tables", []))]
        out.append(s)
    return out


# ------------------------------------------------------------------ the finished report (HTML, PDF, Word)
def printable(db, report: dict, only: Optional[str] = None) -> dict:
    """What every output shows: sections in order with field rows filled in; empty parts left out."""
    secs = []
    for s in report.get("sections", []):
        if only and s["id"] != only:
            continue
        secs.append({"id": s["id"], "title": s.get("title") or s["name"], "state": s.get("state", "todo"),
                     "fields": field_blocks(db, report, s),
                     "paragraphs": [p for p in s.get("paragraphs", []) if (p.get("title") or p.get("text", "").strip())],
                     "images": s.get("images", []),
                     "tables": [csv_printed(t) for t in s.get("tables", []) if t.get("head")]})
    return {"report": report, "sections": secs, "made_at": timefmt.fmt(utcnow(), "%d %b %Y", with_label=False)}


def file_name(report: dict, kind: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", "%s-report" % (report.get("number") or "ticket")).strip("-")
    return "%s.%s" % (base, "docx" if kind == "docx" else "pdf")
