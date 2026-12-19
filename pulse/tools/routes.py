"""Tools: bulk ticket upload (Initiate upload, Upload templates, Upload history)."""
import io
import os
from functools import wraps

from flask import (abort, current_app, flash, redirect, render_template, request, send_file,
                   url_for)
from flask_login import current_user, login_required
from pymongo import ReturnDocument

from .. import bulk
from ..audit import AuditRepository
from ..bulk import BulkError, BulkRepository
from ..db import get_db
from ..menus import VIEW_CREATE, MenuRepository
from ..paging import page_args, paginate
from ..perms import EDIT, can_bulk_upload, menu_level
from ..rbac import is_super_admin
from ..records import RecordRepository
from ..screens import MULTI_CONTROLS, OPTION_CONTROLS, ScreenRepository
from ..util import utcnow
from . import bp

STEPS = [("file", "Category & file"), ("map", "Map columns"), ("values", "Map lookup values"),
         ("validate", "Validate"), ("import", "Import")]


def bulk_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not can_bulk_upload(current_user):
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def _repo() -> BulkRepository:
    return BulkRepository(get_db(), current_app.config["UPLOAD_PATH"])


def _categories():
    """Create sub menus the user may upload into: [{menu, parent, screen, label}]."""
    menus, screens = MenuRepository(get_db()), ScreenRepository(get_db())
    out = []
    for node in menus.tree():
        parent = node["menu"]
        if menu_level(current_user, parent["_id"]) < EDIT:
            continue
        kids = [c for c in node["children"] if c.get("view") == VIEW_CREATE and c.get("screen_id")]
        for c in kids:
            screen = screens.get(c["screen_id"])
            if screen is None:
                continue
            label = "%s %s" % (parent.get("emoji") or "", parent["name"])
            if len(kids) > 1:
                label += " · %s" % c["name"]
            out.append({"menu": c, "parent": parent, "screen": screen, "label": label.strip(),
                        "acronym": menus.acronym_for(parent)})
    return out


def _editable_parents():
    if is_super_admin(current_user):
        return None
    return [m["_id"] for m in MenuRepository(get_db()).parents()
            if menu_level(current_user, m["_id"]) >= EDIT]


def _load(upload_id, own_only=True):
    """The upload and its category; only its uploader (or a Super Admin) may work on it.
    Finished uploads can be opened by anyone who can upload into that category."""
    repo = _repo()
    upload = repo.get(upload_id) or abort(404)
    mine = upload["username"] == current_user.username or is_super_admin(current_user)
    if not mine and (own_only or upload.get("status") != "imported"
                     or menu_level(current_user, upload["parent_id"]) < EDIT):
        abort(403)
    menus = MenuRepository(get_db())
    menu, parent = menus.get(upload["menu_id"]), menus.get(upload["parent_id"])
    screen = ScreenRepository(get_db()).get(upload["screen_id"])
    if menu is None or parent is None or screen is None:
        flash("The ticket category of this upload no longer exists.", "error")
        abort(404)
    return repo, upload, {"menu": menu, "parent": parent, "screen": screen,
                          "acronym": menus.acronym_for(parent)}


def _locked(upload):
    if upload.get("status") in ("imported", "importing"):
        return redirect(url_for("tools.upload", upload_id=upload["_id"]))
    return None


def _render(name, upload=None, step="", **ctx):
    return render_template(name, upload=upload, step=step, steps=STEPS, tools_section="upload"
                           if step else ctx.pop("section", ""), page_title="Bulk upload", **ctx)


def _goto():
    """A same-site path to continue to after saving (from the autosave on leaving a step)."""
    target = request.form.get("goto", "")
    if target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


def _owner_choices():
    users = get_db().users.find({"active": True}, {"username": 1, "display_name": 1})
    return sorted(((u["username"], u.get("display_name") or u["username"]) for u in users),
                  key=lambda x: x[1].lower())


# ---------------------------------------------------------------- step 1
@bp.route("/bulk/new", methods=["GET", "POST"])
@bulk_required
def new_upload():
    cats = _categories()
    repo = _repo()
    allowed = {str(c["menu"]["_id"]) for c in cats}
    parents = {c["parent"]["_id"] for c in cats}
    templates = [t for t in repo.templates() if t["parent_id"] in parents]
    picked_template = request.values.get("template", "")
    picked_menu = request.values.get("menu", "")
    if request.method == "POST":
        template = repo.template(picked_template) if picked_template else None
        if template is not None:
            picked_menu = str(template["menu_id"])
        cat = next((c for c in cats if str(c["menu"]["_id"]) == picked_menu), None)
        upload = request.files.get("file")
        if picked_template and template is None:
            flash("That template no longer exists.", "error")
        elif template is not None and picked_menu not in allowed:
            flash("You can't upload into this template's ticket category.", "error")
        elif cat is None:
            flash("Pick a saved template or a ticket category.", "error")
        elif not upload or not upload.filename:
            flash("Choose the Excel file to upload.", "error")
        else:
            try:
                doc = repo.start(current_user, cat["menu"], cat["parent"], cat["screen"],
                                 os.path.basename(upload.filename), upload, template)
                return redirect(url_for("tools.upload", upload_id=doc["_id"]))
            except BulkError as exc:
                flash(str(exc), "error")
    drafts = list(get_db().bulk_uploads.find({"username": current_user.username,
                                              "status": {"$in": ["draft", "validated"]}}).sort("updated_at", -1).limit(20))
    return _render("tools/step_file.html", None, "file", cats=cats, templates=templates, drafts=drafts,
                   picked_template=picked_template, picked_menu=picked_menu, max_rows=bulk.MAX_ROWS)


@bp.route("/bulk/<upload_id>", methods=["GET", "POST"])
@bulk_required
def upload(upload_id):
    repo, upload, ctx = _load(upload_id, own_only=False)
    if upload.get("status") in ("imported", "importing"):
        return _result(repo, upload, ctx)
    if upload["username"] != current_user.username and not is_super_admin(current_user):
        abort(403)
    if request.method == "POST":
        try:
            picked = request.files.get("file")
            if picked and picked.filename:
                repo.replace_file(upload, os.path.basename(picked.filename), picked, ctx["screen"])
                flash("File replaced. The mapping of the columns it still has is kept.", "success")
            elif request.form.get("sheet") and request.form["sheet"] != upload.get("sheet"):
                repo.change_sheet(upload, request.form["sheet"], ctx["screen"])
            if request.form.get("action") == "next":
                return redirect(url_for("tools.map_columns", upload_id=upload_id))
        except BulkError as exc:
            flash(str(exc), "error")
        return redirect(url_for("tools.upload", upload_id=upload_id))
    data = repo.rows(upload) or {"headers": [], "rows": []}
    return _render("tools/step_file_done.html", upload, "file", ctx=ctx, preview=data["rows"][:5],
                   headers=data["headers"], max_rows=bulk.MAX_ROWS)


@bp.route("/bulk/<upload_id>/discard", methods=["POST"])
@bulk_required
def discard(upload_id):
    repo, upload, _ = _load(upload_id)
    if upload.get("status") in ("imported", "importing"):
        abort(400)
    repo.discard(upload)
    flash("Upload discarded. Nothing was saved.", "success")
    return redirect(url_for("tools.new_upload"))


# ---------------------------------------------------------------- step 2: columns
def _mapping_from_form(upload, screen):
    headers = upload["headers"]
    fmap = bulk.field_map(screen)
    old = upload.get("mapping") or bulk.empty_mapping()
    columns = []
    for i, h in enumerate(headers):
        keys = []
        for k in request.form.getlist("map_%d" % i):
            if k in fmap and k not in keys:
                keys.append(k)
        if keys:
            columns.append([h, keys])
    primary = ""
    raw = request.form.get("primary", "")
    if raw.isdigit() and int(raw) < len(headers):
        keys = dict(columns).get(headers[int(raw)], [])
        primary = next((k for k in keys if bulk.is_text(fmap[k])), "")
        if not primary:
            flash("The primary column must fill a text field.", "error")
    date_col = request.form.get("date_column", "")
    date_col = headers[int(date_col)] if date_col.isdigit() and int(date_col) < len(headers) else ""
    fixed = {}
    for f in bulk.mappable_fields(screen):
        value = request.form.get("fixed_" + f["key"], "").strip()
        if value:
            fixed[f["key"]] = value
    owner = request.form.get("owner", "")
    owner = owner if owner in {u for u, _ in _owner_choices()} else ""
    fmt = request.form.get("date_format", "auto")
    return dict(old, columns=columns, primary=primary, date_column=date_col, fixed=fixed, owner=owner,
                date_format=fmt if fmt in bulk.DATE_FORMATS else "auto")


def _template_save(repo, upload):
    name = request.form.get("template_name", "")

    def may_replace(t):
        return t.get("created_by") == current_user.username or is_super_admin(current_user) \
            or t["_id"] == upload.get("template_id")
    try:
        tpl, replaced = repo.save_template(upload, name, current_user, may_replace)
        flash("Template “%s” %s. Everyone allowed to upload can use it." % (tpl["name"], "updated" if replaced else "saved"),
              "success")
    except BulkError as exc:
        flash(str(exc), "error")


def _option_fields_mapped(upload, screen):
    fmap = bulk.field_map(screen)
    return any(fmap.get(k, {}).get("control") in OPTION_CONTROLS
               for _, keys in (upload.get("mapping") or {}).get("columns", []) for k in keys)


@bp.route("/bulk/<upload_id>/map", methods=["GET", "POST"])
@bulk_required
def map_columns(upload_id):
    repo, upload, ctx = _load(upload_id)
    locked = _locked(upload)
    if locked:
        return locked
    screen = ctx["screen"]
    if request.method == "POST":
        repo.save_mapping(upload, _mapping_from_form(upload, screen))
        action = request.form.get("action", "")
        if action == "save_template":
            _template_save(repo, upload)
        elif _goto():
            return redirect(_goto())
        elif action == "next":
            problems = bulk.mapping_problems(upload["mapping"], screen, upload["headers"])
            if not problems:
                target = "tools.lookup_values" if _option_fields_mapped(upload, screen) else "tools.validate"
                return redirect(url_for(target, upload_id=upload_id))
            for p in problems:
                flash(p, "error")
        return redirect(url_for("tools.map_columns", upload_id=upload_id))
    data = repo.rows(upload) or {"headers": [], "rows": []}
    mapping = upload.get("mapping") or bulk.empty_mapping()
    cols = bulk.columns_of(mapping)
    fields = bulk.mappable_fields(screen)
    fmap = {f["key"]: f for f in fields}
    samples = {}
    for i, h in enumerate(data["headers"]):
        samples[h] = next((bulk.plain(r["v"][i]) for r in data["rows"] if bulk.plain(r["v"][i])), "")
    source = {k: c for c, keys in cols.items() for k in keys}
    primary_col = source.get(mapping.get("primary"), "")
    return _render("tools/step_map.html", upload, "map", ctx=ctx, headers=data["headers"], cols=cols,
                   samples=samples, fields=fields, fmap=fmap, mapping=mapping, source=source,
                   primary_col=primary_col, required=[f for f in fields if f.get("required")],
                   skipped=bulk.skipped_required(screen), owners=_owner_choices(),
                   date_formats=bulk.DATE_FORMATS, option_controls=OPTION_CONTROLS,
                   problems=bulk.mapping_problems(mapping, screen, data["headers"]),
                   auto=len(cols))


# ---------------------------------------------------------------- step 3: lookup values
@bp.route("/bulk/<upload_id>/values", methods=["GET", "POST"])
@bulk_required
def lookup_values(upload_id):
    repo, upload, ctx = _load(upload_id)
    locked = _locked(upload)
    if locked:
        return locked
    screen = ctx["screen"]
    data = repo.rows(upload) or {"headers": [], "rows": []}
    mapping = upload.get("mapping") or bulk.empty_mapping()
    if request.method == "POST":
        lookups = {k: [list(p) for p in v] for k, v in (mapping.get("lookups") or {}).items()}
        n = 0
        while "lkf__%d" % n in request.form:
            key, low = request.form["lkf__%d" % n], request.form.get("lkr__%d" % n, "")
            value = request.form.get("lkv__%d" % n, "")
            pairs = [p for p in lookups.get(key, []) if p[0] != low]
            if value:
                pairs.append([low, value])
            lookups[key] = pairs
            n += 1
        repo.save_mapping(upload, dict(mapping, lookups=lookups))
        action = request.form.get("action", "")
        if action == "save_template":
            _template_save(repo, upload)
        elif _goto():
            return redirect(_goto())
        elif action == "next":
            return redirect(url_for("tools.validate", upload_id=upload_id))
        return redirect(url_for("tools.lookup_values", upload_id=upload_id))
    groups = bulk.lookup_rows(mapping, screen, data)
    return _render("tools/step_values.html", upload, "values", ctx=ctx, groups=groups,
                   missing=sum(g["missing"] for g in groups), multi=MULTI_CONTROLS)


# ---------------------------------------------------------------- step 4: validate
@bp.route("/bulk/<upload_id>/validate", methods=["GET", "POST"])
@bulk_required
def validate(upload_id):
    repo, upload, ctx = _load(upload_id)
    locked = _locked(upload)
    if locked:
        return locked
    screen = ctx["screen"]
    mapping = upload.get("mapping") or bulk.empty_mapping()
    problems = bulk.mapping_problems(mapping, screen, upload.get("headers", []))
    if request.method == "POST":
        if request.form.get("action") == "save_template":
            _template_save(repo, upload)
            return redirect(url_for("tools.validate", upload_id=upload_id))
        if problems:
            for p in problems:
                flash(p, "error")
            return redirect(url_for("tools.map_columns", upload_id=upload_id))
        result = bulk.validate(get_db(), screen, repo.rows(upload), mapping)
        repo.store_result(upload, result)
        return redirect(url_for("tools.validate", upload_id=upload_id))
    current = repo.is_validated(upload)
    stored = repo.summary(upload) if current else None
    page, per_page = page_args(50)
    fail_lines = []
    for f in (stored or {}).get("fails", []):
        for p in f["problems"]:
            fail_lines.append(dict(p, row=f["row"], key=f["key"]))
    dups = (stored or {}).get("dups", [])
    return _render("tools/step_validate.html", upload, "validate", ctx=ctx, current=current,
                   counts=upload.get("counts") or {}, stored=stored, problems=problems,
                   fail_lines=paginate(fail_lines, page, per_page), fail_total=len(fail_lines),
                   page=page, page_size=per_page, dups=dups[:200], dup_total=len(dups),
                   months=_months(stored, ctx["acronym"]), fmap=bulk.field_map(screen),
                   option_step=_option_fields_mapped(upload, screen))


def _months(stored, acronym):
    import calendar

    out = []
    for period, n in ((stored or {}).get("months") or {}).items():
        y, m = period.split("-")
        out.append({"label": "%s %s" % (calendar.month_name[int(m)], y), "count": n,
                    "prefix": "%s-%s-%s" % (m, y[2:], acronym)})
    return out


# ---------------------------------------------------------------- step 5: import
@bp.route("/bulk/<upload_id>/import", methods=["POST"])
@bulk_required
def run_import(upload_id):
    repo, upload, ctx = _load(upload_id)
    if not repo.is_validated(upload):
        flash("The file or mapping changed since the last validation. Validate again first.", "error")
        return redirect(url_for("tools.validate", upload_id=upload_id))
    claimed = get_db().bulk_uploads.find_one_and_update(
        {"_id": upload["_id"], "status": {"$nin": ["imported", "importing"]}},
        {"$set": {"status": "importing", "updated_at": utcnow()}}, return_document=ReturnDocument.AFTER)
    if claimed is None:
        return redirect(url_for("tools.upload", upload_id=upload_id))
    screen = ctx["screen"]
    try:
        result = bulk.validate(get_db(), screen, repo.rows(upload), upload["mapping"])
        if not result["ok"]:
            get_db().bulk_uploads.update_one({"_id": upload["_id"]}, {"$set": {"status": "validated"}})
            flash("No rows can be imported: every row is a duplicate or has a problem.", "error")
            return redirect(url_for("tools.validate", upload_id=upload_id))
        records = RecordRepository(get_db(), current_app.config["UPLOAD_PATH"])
        created = bulk.import_rows(get_db(), records, screen, upload, result, current_user, ctx["acronym"])
    except Exception:
        get_db().bulk_uploads.update_one({"_id": upload["_id"]}, {"$set": {"status": "validated"}})
        raise
    ref = _next_ref()
    upload["ref"] = ref
    repo.store_result(upload, result, status="imported", extra={
        "created": created, "ref": ref, "imported_at": utcnow(), "first_number": created[0]["number"],
        "last_number": created[-1]["number"]})
    stored = repo.summary(upload)
    stored["imported"] = True
    repo._write(upload, "result.json", stored)
    repo.used_template(upload.get("template_id"))
    title = "%s tickets created from %s" % ("{:,}".format(len(created)), upload.get("filename", "a file"))
    changes = [{"key": "file", "label": "File", "old": None, "new": upload.get("filename", "")},
               {"key": "category", "label": "Category", "old": None, "new": ctx["parent"]["name"]},
               {"key": "created", "label": "Tickets created", "old": None,
                "new": "%s (%s … %s)" % ("{:,}".format(len(created)), created[0]["number"], created[-1]["number"])},
               {"key": "dups", "label": "Duplicates skipped", "old": None, "new": "{:,}".format(len(result["dups"]))},
               {"key": "fails", "label": "Rows with problems (not imported)", "old": None,
                "new": "{:,}".format(len(result["fails"]))}]
    AuditRepository(get_db()).log_bulk(screen, upload, current_user, title, changes,
                                       {"menu_id": upload["menu_id"], "screen_id": screen["_id"]})
    flash("%s tickets created. %s duplicates and %s rows with problems were skipped."
          % ("{:,}".format(len(created)), "{:,}".format(len(result["dups"])), "{:,}".format(len(result["fails"]))),
          "success")
    return redirect(url_for("tools.upload", upload_id=upload_id))


def _next_ref() -> str:
    from ..timefmt import now_local

    local = now_local()
    doc = get_db().counters.find_one_and_update(
        {"screen_id": None, "field": "bulk_no", "period": local.strftime("%Y-%m")},
        {"$inc": {"seq": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
    return "BU-%s-%03d" % (local.strftime("%m-%y"), doc["seq"])


def _result(repo, upload, ctx):
    stored = repo.summary(upload) or {}
    ledger = MenuRepository(get_db()).ledger_for(ctx["parent"])
    dups = stored.get("dups", [])
    fails = stored.get("fails", [])
    return _render("tools/result.html", upload, "import", ctx=ctx, counts=upload.get("counts") or {},
                   months=_months(stored, ctx["acronym"]), ledger=ledger, dups=dups[:50],
                   dup_total=len(dups), fail_total=len(fails), created=stored.get("created", []))


@bp.route("/bulk/<upload_id>/report")
@bulk_required
def report(upload_id):
    """Excel of the file's rows with the result of each: created / duplicate / failed and why."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    repo, upload, _ = _load(upload_id, own_only=False)
    data = repo.rows(upload)
    stored = repo.summary(upload)
    if data is None or stored is None:
        flash("Validate the file first.", "error")
        return redirect(url_for("tools.validate", upload_id=upload_id))
    headers, rows = bulk.report_rows(data, stored)
    if request.args.get("only") == "problems":
        rows = [r for r in rows if r[1] in ("Failed", "Duplicate · skipped")]
    wb = Workbook()
    ws = wb.active
    ws.title = "Result"
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="533AFD")
    fills = {"Created": "E3F6EE", "Will be created": "E3F6EE", "Duplicate · skipped": "FFF4DC", "Failed": "FDE8EF"}
    for r in rows:
        ws.append(r)
        fill = fills.get(r[1])
        if fill:
            ws.cell(row=ws.max_row, column=2).fill = PatternFill("solid", fgColor=fill)
    ws.column_dimensions["B"].width = 20
    ws.column_dimensions["C"].width = 18
    ws.column_dimensions["D"].width = 70
    ws.freeze_panes = "B2"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    stem = os.path.splitext(upload.get("filename") or "upload")[0]
    suffix = "result" if upload.get("status") == "imported" else "check"
    return send_file(buf, as_attachment=True, download_name="%s - %s.xlsx" % (stem, suffix),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ---------------------------------------------------------------- templates and history
@bp.route("/bulk/templates")
@bulk_required
def templates():
    repo = _repo()
    rows = repo.templates(_editable_parents())
    screens = {}
    for t in rows:
        sid = t["screen_id"]
        if sid not in screens:
            screens[sid] = ScreenRepository(get_db()).get(sid)
        fmap = bulk.field_map(screens[sid]) if screens[sid] else {}
        t["primary_label"] = fmap.get(t["mapping"].get("primary"), {}).get("label", "—")
        t["column_count"] = len(t["mapping"].get("columns", []))
        t["can_delete"] = t.get("created_by") == current_user.username or is_super_admin(current_user)
    page, per_page = page_args()
    return _render("tools/templates.html", section="templates", rows=paginate(rows, page, per_page),
                   total=len(rows), page=page, page_size=per_page)


@bp.route("/bulk/templates/<template_id>/delete", methods=["POST"])
@bulk_required
def delete_template(template_id):
    repo = _repo()
    t = repo.template(template_id) or abort(404)
    if t.get("created_by") != current_user.username and not is_super_admin(current_user):
        abort(403)
    repo.delete_template(t)
    flash("Template “%s” deleted." % t["name"], "success")
    return redirect(url_for("tools.templates"))


@bp.route("/bulk/history")
@bulk_required
def history():
    rows = _repo().history(current_user.username, _editable_parents())
    page, per_page = page_args()
    return _render("tools/history.html", section="history", rows=paginate(rows, page, per_page),
                   total=len(rows), page=page, page_size=per_page)
