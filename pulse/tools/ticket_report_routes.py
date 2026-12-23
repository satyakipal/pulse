"""Tools > Ticket reports: one Word / PDF report per ticket, written section by section."""
from functools import wraps

from flask import (Response, abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_file, url_for)
from flask_login import current_user, login_required

from .. import features
from .. import ticket_reports as tr
from ..db import get_db
from ..records import user_directory
from ..report_builder import md_html
from ..util import oid
from . import bp

FEATURE = "ticket_reports"


def can_use(user) -> bool:
    return features.allowed(user, get_db(), FEATURE)


def tr_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not can_use(current_user):
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def _root() -> str:
    return current_app.config["UPLOAD_PATH"]


def _report(report_id) -> dict:
    return tr.get(get_db(), report_id) or abort(404)


def _sec(report, sid) -> dict:
    return tr.section(report, sid) or abort(404)


def _name(username: str) -> str:
    d = user_directory().get(username)
    return d["name"] if d else (username or "")


def _ctx(**kw):
    kw.setdefault("tools_section", "ticket_reports")
    kw.setdefault("name", _name)
    kw.setdefault("states", tr.STATES)
    kw.setdefault("styles", tr.STYLES)
    kw.setdefault("kinds", tr.KINDS)
    return kw


def _rev():
    try:
        return int(request.form.get("rev", ""))
    except ValueError:
        return None


# ------------------------------------------------------------------ list and start
@bp.route("/ticket-reports")
@tr_required
def tr_list():
    db = get_db()
    from .. import reports_hub as hub

    d_from, d_to, since, until, err = hub.date_range(request.args.get("from", ""), request.args.get("to", ""))
    if err:
        flash(err, "info")
    f = {"q": request.args.get("q", ""), "parent_id": request.args.get("parent_id", ""),
         "state": request.args.get("state", ""), "from": d_from.isoformat(), "to": d_to.isoformat()}
    types = hub.ticket_types(db)
    tpls = list(db.tr_templates.find({}).sort("name_lower", 1))
    names = {str(t["_id"]): t["name"] for t in types}
    return render_template("tools/tr_list.html", **_ctx(
        rows=tr.list_reports(db, f["q"], f["parent_id"], f["state"], since=since, until=until), f=f, types=types, templates=tpls,
        type_names=names, progress=tr.progress, report_state=tr.report_state, can_delete=tr.can_delete,
        page_title="Ticket reports"))


@bp.route("/ticket-reports/lookup")
@tr_required
def tr_lookup():
    db = get_db()
    rec = tr.find_ticket(db, request.args.get("parent_id", ""), request.args.get("q", ""))
    if not rec:
        return jsonify({"found": False})
    screen = db.screens.find_one({"_id": rec.get("screen_id")})
    old = tr.for_ticket(db, rec["_id"])
    return jsonify({"found": True, "number": rec.get("number", ""), "title": tr.ticket_title(screen, rec),
                    "has_report": bool(old)})


@bp.route("/ticket-reports/new", methods=["POST"])
@tr_required
def tr_new():
    db = get_db()
    pid = request.form.get("parent_id", "")
    parent = next((p for p in tr.ticket_types(db) if str(p["_id"]) == pid), None)
    if not parent:
        flash("Pick a ticket type.", "error")
        return redirect(url_for("tools.tr_list"))
    text = (request.form.get("ticket") or "").strip()
    rec = tr.find_ticket(db, pid, text)
    if not rec:
        flash("No %s ticket with the number or ID “%s”." % (parent["name"], text), "error")
        return redirect(url_for("tools.tr_list", parent_id=pid))
    try:
        doc = tr.create(db, parent, rec, current_user.username, request.form.get("template_id", ""))
    except tr.ReportError as exc:
        flash(str(exc), "error")
        return redirect(url_for("tools.tr_list", parent_id=pid))
    if doc.get("existing"):
        flash("%s already has a report: opened it. Delete it first to start again." % rec.get("number", ""), "info")
    elif doc.get("template"):
        flash("Report started from the template “%s”." % doc["template"], "success")
    else:
        flash("Report started. Add its first section.", "success")
    return redirect(url_for("tools.tr_report", report_id=doc["_id"]))


@bp.route("/ticket-reports/templates/<tid>/delete", methods=["POST"])
@tr_required
def tr_template_delete(tid):
    db = get_db()
    tpl = tr.get_template(db, tid) or abort(404)
    tr.delete_template(db, tpl["_id"])
    flash("Template “%s” deleted." % tpl["name"], "success")
    return redirect(url_for("tools.tr_list") + "#templates")


# ------------------------------------------------------------------ one report
@bp.route("/ticket-reports/<report_id>", methods=["GET", "POST"])
@tr_required
def tr_report(report_id):
    db = get_db()
    report = _report(report_id)
    me = current_user.username
    here = url_for("tools.tr_report", report_id=report_id)
    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "add":
                sec = tr.add_section(db, report, request.form.get("name", ""), request.form.get("title", ""), me)
                return redirect(url_for("tools.tr_section", report_id=report_id, sid=sec["id"]))
            if action.startswith(("up:", "down:")):
                kind, sid = action.split(":", 1)
                tr.move_section(db, report, sid, -1 if kind == "up" else 1, me)
            elif action.startswith("delete:"):
                sec = _sec(report, action[7:])
                tr.remove_section(db, report, sec["id"], me, _root())
                flash("Section “%s” deleted." % sec["name"], "success")
            elif action in ("complete", "reopen"):
                tr.mark_report(db, report, action == "complete", me)
                flash("Report marked complete." if action == "complete" else "Report reopened.", "success")
            elif action == "save_tpl":
                tpl, replaced = tr.save_template(db, report, request.form.get("tpl_name", ""), me)
                flash("Template “%s” %s with %d sections. Pick it when you start the next %s report."
                      % (tpl["name"], "updated" if replaced else "saved", len(tpl["sections"]),
                         report.get("parent_name", "")), "success")
        except tr.ReportError as exc:
            flash(str(exc), "error")
        return redirect(here)
    tpl_names = [t["name"] for t in tr.templates_for(db, report["parent_id"])]
    return render_template("tools/tr_report.html", **_ctx(
        report=report, prog=tr.progress(report), state=tr.report_state(report), tpl_names=tpl_names,
        can_delete=tr.can_delete,
        page_title="%s report" % report.get("number", "")))


@bp.route("/ticket-reports/<report_id>/delete", methods=["POST"])
@tr_required
def tr_delete(report_id):
    report = _report(report_id)
    if not tr.can_delete(report, current_user):
        abort(403)
    tr.delete(get_db(), report, _root())
    flash("Report for %s deleted." % report.get("number", ""), "success")
    return redirect(url_for("tools.tr_list"))


# ------------------------------------------------------------------ one section
@bp.route("/ticket-reports/<report_id>/s/<sid>", methods=["GET", "POST"])
@tr_required
def tr_section(report_id, sid):
    db = get_db()
    report = _report(report_id)
    sec = _sec(report, sid)
    record = db.records.find_one({"_id": oid(report["record_id"])}) or {}
    screen = tr.ticket_screen(db, record, report.get("parent_id", "")) if record else None
    choices = tr.field_choices(screen)
    tables = tr.table_fields(screen)
    me = current_user.username
    here = url_for("tools.tr_section", report_id=report_id, sid=sid)
    if request.method == "POST":
        action = request.form.get("action", "save")
        if action == "delete_section":
            tr.remove_section(db, report, sid, me, _root())
            flash("Section “%s” deleted." % sec["name"], "success")
            return redirect(url_for("tools.tr_report", report_id=report_id))
        tr.apply_form(sec, request.form, choices, tables)
        anchor = ""
        state = None
        try:
            files = [f for f in request.files.getlist("images") if f and f.filename is not None]
            added = 0
            for f in files:
                data = f.read()
                if data:
                    tr.add_image(_root(), report, sec, f.filename or "pasted image", data)
                    added += 1
            if added:
                anchor = "#images"
                flash("%d image%s added. Give %s a caption if you like." % (added, "" if added == 1 else "s",
                                                                          "it" if added == 1 else "them"), "success")
            new_csv = request.files.get("csv_new")
            if new_csv and new_csv.filename:
                t = tr.add_table(sec, request.form.get("csv_new_title", ""), new_csv.filename, new_csv.read())
                flash("Table added from %s: %d rows." % (new_csv.filename, len(t["rows"])), "success")
                anchor = "#tables"
            for t in sec.get("tables", []):
                up = request.files.get("csv_%s" % t["id"])
                if up and up.filename:
                    tr.replace_table(sec, t["id"], up.filename, up.read())
                    flash("Table “%s” filled from %s: %d rows." % (t["title"] or "untitled", up.filename,
                                                                   len(t["rows"])), "success")
                    anchor = "#tables"
            if action == "addpara":
                tr.add_paragraph(sec)
                anchor = "#paragraphs"
            elif action.startswith("delpara:"):
                tr._remove(sec.get("paragraphs", []), action[8:])
                anchor = "#paragraphs"
            elif action.startswith(("uppara:", "downpara:")):
                kind, pid = action.split(":", 1)
                tr.move_item(sec.get("paragraphs", []), pid, -1 if kind == "uppara" else 1)
                anchor = "#paragraphs"
            elif action.startswith("delimg:"):
                tr.remove_image(_root(), report, sec, action[7:])
                anchor = "#images"
            elif action.startswith(("upimg:", "downimg:")):
                kind, iid = action.split(":", 1)
                tr.move_item(sec.get("images", []), iid, -1 if kind == "upimg" else 1)
                anchor = "#images"
            elif action.startswith("deltable:"):
                tr._remove(sec.get("tables", []), action[9:])
                anchor = "#tables"
            elif action == "complete":
                state = "complete"
            elif action == "reopen":
                state = "working"
        except tr.ReportError as exc:
            flash(str(exc), "error")
        try:
            tr.store_section(db, report, sec, me, _rev(), state=state)
        except tr.ReportError as exc:
            flash(str(exc), "error")
            return redirect(here)
        if action == "complete":
            flash("“%s” marked complete." % sec["name"], "success")
            return redirect(url_for("tools.tr_report", report_id=report_id))
        if action == "preview":
            return redirect(url_for("tools.tr_view", report_id=report_id, sid=sid, back=here))
        if action == "save":
            flash("Saved.", "success")
        return redirect(here + anchor)
    labels = dict(choices)
    values = {k: tr.field_value(screen, record, k) for k, _ in choices} if record else {}
    ids = [x["id"] for x in report["sections"]]
    i = ids.index(sid)
    return render_template("tools/tr_section.html", **_ctx(
        report=report, s=sec, n=i + 1, choices=choices, labels=labels, values=values,
        table_fields=tables, picked_columns=tr.picked_columns, csv_columns=tr.csv_columns,
        prev_id=ids[i - 1] if i else None, next_id=ids[i + 1] if i + 1 < len(ids) else None,
        max_images=tr.MAX_IMAGES, page_title="%s · %s" % (sec["name"], report.get("number", ""))))


@bp.route("/ticket-reports/<report_id>/img/<iid>")
@tr_required
def tr_image(report_id, iid):
    report = _report(report_id)
    im = next((x for s in report["sections"] for x in s.get("images", []) if x["id"] == iid), None) or abort(404)
    path = tr.image_path(_root(), report, im)
    try:
        return send_file(path, max_age=3600)
    except FileNotFoundError:
        abort(404)


# ------------------------------------------------------------------ preview and download
def _style():
    s = request.args.get("style", "pulse")
    return s if s in dict(tr.STYLES) else "pulse"


@bp.route("/ticket-reports/<report_id>/view")
@tr_required
def tr_view(report_id):
    report = _report(report_id)
    sid = request.args.get("sid") or None
    if sid:
        _sec(report, sid)
    back = request.args.get("back", "")
    if not back.startswith("/"):
        back = url_for("tools.tr_report", report_id=report_id)
    doc = tr.printable(get_db(), report, sid)
    return render_template("tools/tr_view.html", doc=doc, report=report, style=_style(), sid=sid, back=back,
                           styles=tr.STYLES, kinds=tr.KINDS, one=bool(sid), md=md_html)


@bp.route("/ticket-reports/<report_id>/download")
@tr_required
def tr_download(report_id):
    from ..tr_export import build

    report = _report(report_id)
    kind = request.args.get("kind", "pdf")
    kind = kind if kind in dict(tr.KINDS) else "pdf"
    data = build(tr.printable(get_db(), report), kind, _style(), _root())
    mime = ("application/vnd.openxmlformats-officedocument.wordprocessingml.document" if kind == "docx"
            else "application/pdf")
    return Response(data, mimetype=mime,
                    headers={"Content-Disposition": 'attachment; filename="%s"' % tr.file_name(report, kind)})
