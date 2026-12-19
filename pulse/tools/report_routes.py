"""Tools > Report builder: monthly, weekly and custom reports, filled from data, edited by people."""
from functools import wraps

from flask import (Response, abort, current_app, flash, jsonify, redirect, render_template, request,
                   url_for)
from flask_login import current_user, login_required

from .. import features
from .. import report_builder as rb
from ..db import get_db
from ..menus import MenuRepository
from ..rbac import is_super_admin
from ..records import user_directory
from . import bp

FEATURE = "report_builder"


def can_build(user) -> bool:
    return features.allowed(user, get_db(), FEATURE)


def builder_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not can_build(current_user):
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def _app_name() -> str:
    return (current_app.config["PULSE"].get("app") or {}).get("name") or "Pulse"


def _report(report_id) -> dict:
    return rb.get(get_db(), report_id) or abort(404)


def _section(report, sid) -> dict:
    return rb.section(report, sid) or abort(404)


def _name(username: str) -> str:
    d = user_directory().get(username)
    return d["name"] if d else (username or "")


def _parents():
    db = get_db()
    return [p for p in MenuRepository(db).parents() if p.get("active", True) and rb.screens_of(db, p["_id"])]


def _ctx(**kw):
    kw.setdefault("tools_section", "reports")
    kw.setdefault("name", _name)
    return kw


# ------------------------------------------------------------------ list and new
@bp.route("/reports")
@builder_required
def rb_list():
    db = get_db()
    f = {"q": request.args.get("q", ""), "kind": request.args.get("kind", ""), "state": request.args.get("state", "")}
    rows = rb.list_reports(db, f["q"], f["kind"], f["state"])
    return render_template("tools/rb_list.html", **_ctx(rows=rows, f=f, kinds=rb.KINDS, page_title="Report builder"))


@bp.route("/reports/new", methods=["GET", "POST"])
@builder_required
def rb_new():
    db = get_db()
    form = request.form if request.method == "POST" else request.args
    kind = form.get("kind", "monthly")
    error = None
    if request.method == "POST":
        try:
            p = rb.period(kind, form.get("month", "") if kind == "monthly" else form.get("week", ""),
                          form.get("from", ""), form.get("to", ""))
            start = form.get("start", "template")
            sections = None
            if start.startswith("copy:"):
                src = rb.get(db, start[5:])
                if not src:
                    raise rb.BuilderError("That report no longer exists.")
                sections = [rb.new_section(db, s["type"], s["title"]["value"], dict(s["config"])) for s in src["sections"]]
            elif start == "blank":
                sections = []
            doc = rb.create(db, kind, p, current_user.username, sections=sections, title=form.get("title", ""))
            flash("%s is ready. Every section is filled from data; change anything you like." % doc["ref"], "success")
            return redirect(url_for("tools.rb_report", report_id=doc["_id"]))
        except rb.BuilderError as exc:
            error = str(exc)
    p = None
    try:
        p = rb.period(kind)
    except rb.BuilderError:
        pass
    recent = rb.list_reports(db, limit=20)
    has_tpl = bool((db.settings.find_one({"_id": "report_builder_template"}) or {}).get("sections"))
    return render_template("tools/rb_new.html", **_ctx(kinds=rb.KINDS, kind=kind, p=p, error=error, recent=recent,
                                                       form=form, has_tpl=has_tpl, page_title="New report"))


# ------------------------------------------------------------------ one report
@bp.route("/reports/<report_id>")
@builder_required
def rb_report(report_id):
    db = get_db()
    report = _report(report_id)
    return render_template("tools/rb_report.html", **_ctx(
        report=report, p=rb.stored_period(report), edited=rb.edited_count, types=rb.TYPES,
        parents=_parents(), versions=rb.versions(db, report["_id"]), tips=rb.gaps(report),
        page_title=report["title"]))


def _save(report, what):
    try:
        rb.store(get_db(), report, current_user.username, what, expect_version=int(request.form.get("version", -1)))
        return True
    except (rb.BuilderError, ValueError) as exc:
        flash(str(exc), "error")
        return False


@bp.route("/reports/<report_id>/title", methods=["POST"])
@builder_required
def rb_title(report_id):
    report = _report(report_id)
    title = (request.form.get("title") or "").strip()
    if title:
        report["title"] = title[:160]
        if _save(report, "Renamed the report"):
            flash("Saved.", "success")
    return redirect(url_for("tools.rb_report", report_id=report_id))


@bp.route("/reports/<report_id>/sections/add", methods=["POST"])
@builder_required
def rb_add_section(report_id):
    db = get_db()
    report = _report(report_id)
    type_ = request.form.get("type", "summary")
    parent_id = request.form.get("parent_id") or None
    title = (request.form.get("title") or "").strip()
    try:
        if type_ not in rb.NO_TICKETS:
            parent = next((p for p in _parents() if str(p["_id"]) == parent_id), None)
            if not parent:
                raise rb.BuilderError("Pick a ticket type for the section.")
            title = title or parent["name"]
        else:
            title = title or {"grid": "Health status", "tally": "Tickets tally"}.get(type_, "Notes")
        s = rb.new_section(db, type_, title, rb.default_config(db, type_, parent_id))
        s["content"] = rb.fill(db, s, rb.stored_period(report))
        report["sections"].append(s)
        if _save(report, "Added section “%s”" % title):
            flash("Section added and filled from data. Use Settings to narrow it (for example by entity).", "success")
            return redirect(url_for("tools.rb_section", report_id=report_id, sid=s["id"]))
    except rb.BuilderError as exc:
        flash(str(exc), "error")
    return redirect(url_for("tools.rb_report", report_id=report_id))


@bp.route("/reports/<report_id>/sections/<sid>/move", methods=["POST"])
@builder_required
def rb_move(report_id, sid):
    report = _report(report_id)
    _section(report, sid)
    rb.move_section(report, sid, -1 if request.form.get("dir") == "up" else 1)
    _save(report, "Reordered sections")
    return redirect(url_for("tools.rb_report", report_id=report_id))


@bp.route("/reports/<report_id>/sections/<sid>/delete", methods=["POST"])
@builder_required
def rb_delete_section(report_id, sid):
    report = _report(report_id)
    s = _section(report, sid)
    report["sections"] = [x for x in report["sections"] if x["id"] != sid]
    if _save(report, "Removed section “%s”" % s["title"]["value"]):
        flash("Section removed. Restore an earlier version to bring it back.", "success")
    return redirect(url_for("tools.rb_report", report_id=report_id))


@bp.route("/reports/<report_id>/refresh", methods=["POST"])
@builder_required
def rb_refresh(report_id):
    db = get_db()
    report = _report(report_id)
    sid = request.form.get("sid") or None
    rb.refresh(db, report, current_user.username, only=sid)
    if _save(report, "Refreshed from data" + (" (one section)" if sid else "")):
        flash("Numbers refreshed from data. Values people changed were kept.", "success")
    if sid:
        return redirect(url_for("tools.rb_section", report_id=report_id, sid=sid))
    return redirect(url_for("tools.rb_report", report_id=report_id))


@bp.route("/reports/<report_id>/template", methods=["POST"])
@builder_required
def rb_template(report_id):
    n = rb.save_template(get_db(), _report(report_id), current_user.username)
    flash("Saved these %d sections as the template for new reports." % n, "success")
    return redirect(url_for("tools.rb_report", report_id=report_id))


@bp.route("/reports/<report_id>/duplicate", methods=["POST"])
@builder_required
def rb_duplicate(report_id):
    doc = rb.duplicate(get_db(), _report(report_id), current_user.username)
    flash("Copied to %s." % doc["ref"], "success")
    return redirect(url_for("tools.rb_report", report_id=doc["_id"]))


@bp.route("/reports/<report_id>/delete", methods=["POST"])
@builder_required
def rb_delete(report_id):
    report = _report(report_id)
    if report["created_by"] != current_user.username and not is_super_admin(current_user):
        abort(403)
    rb.delete(get_db(), report)
    flash("%s deleted." % report["ref"], "success")
    return redirect(url_for("tools.rb_list"))


@bp.route("/reports/<report_id>/versions/<int:version>/restore", methods=["POST"])
@builder_required
def rb_restore(report_id, version):
    report = _report(report_id)
    try:
        rb.restore(get_db(), report, version, current_user.username)
        flash("Version %d restored as version %d." % (version, report["version"]), "success")
    except rb.BuilderError as exc:
        flash(str(exc), "error")
    return redirect(url_for("tools.rb_report", report_id=report_id))


@bp.route("/reports/<report_id>/versions/<int:version>")
@builder_required
def rb_version(report_id, version):
    db = get_db()
    report = _report(report_id)
    v = db.rb_versions.find_one({"report_id": report["_id"], "version": version}) or abort(404)
    snap = dict(report, sections=v["sections"], title=v.get("title", report["title"]))
    return render_template("tools/rb_final.html", **rb.render_context(snap, _app_name()), draft=True)


# ------------------------------------------------------------------ one section
@bp.route("/reports/<report_id>/s/<sid>", methods=["GET", "POST"])
@builder_required
def rb_section(report_id, sid):
    db = get_db()
    report = _report(report_id)
    s = _section(report, sid)
    if request.method == "POST":
        rb.apply_form(s, request.form)
        action = request.form.get("action", "save")
        try:
            if action.startswith("addrow:"):
                rb.add_row(s, action[7:])
            elif action.startswith("addticket"):
                rb.add_ticket(db, s, request.form.get("ticket_number", ""), rb.stored_period(report), action[10:])
            elif action == "addseries":
                rb.add_series(s)
            elif action.startswith("remove:"):
                _, table, row_id = action.split(":", 2)
                rb.remove_row(s, table, row_id)
        except rb.BuilderError as exc:
            flash(str(exc), "error")
        if _save(report, "Edited “%s”" % s["title"]["value"]):
            if action == "save":
                flash("Saved as version %d." % report["version"], "success")
            elif action == "next":
                ids = [x["id"] for x in report["sections"]]
                i = ids.index(sid)
                if i + 1 < len(ids):
                    return redirect(url_for("tools.rb_section", report_id=report_id, sid=ids[i + 1]))
                return redirect(url_for("tools.rb_report", report_id=report_id) + "#generate")
        return redirect(url_for("tools.rb_section", report_id=report_id, sid=sid) + (request.form.get("anchor") or ""))
    ts = rb.TicketSet(db, s["config"]) if s["type"] not in rb.NO_TICKETS else None
    ids = [x["id"] for x in report["sections"]]
    return render_template("tools/rb_section.html", **_ctx(
        report=report, s=s, ts=ts, p=rb.stored_period(report), edited=rb.edited_count,
        prev_id=ids[ids.index(sid) - 1] if ids.index(sid) > 0 else None,
        next_id=ids[ids.index(sid) + 1] if ids.index(sid) + 1 < len(ids) else None,
        svg=rb.chart_svg, legend=rb.legend, chart_types=rb.CHART_TYPES, md=rb.md_html, totals_row=rb.totals_row,
        table_kind=rb.table_kind, table_notes=rb.table_notes, state_colour=rb.state_colour,
        sources=[ts_.parent["name"] for ts_, _ in rb.tally_sources(db, s["config"])] if s["type"] == "tally" else [],
        page_title=s["title"]["value"]))


@bp.route("/reports/<report_id>/s/<sid>/settings", methods=["GET", "POST"])
@builder_required
def rb_settings(report_id, sid):
    db = get_db()
    report = _report(report_id)
    s = _section(report, sid)
    if request.method == "POST":
        try:
            rb.apply_settings(db, s, request.form)
            rb.refresh(db, report, current_user.username, only=sid)
            if _save(report, "Changed settings of “%s”" % s["title"]["value"]):
                flash("Settings saved and the section refilled from data. Your edits were kept.", "success")
                return redirect(url_for("tools.rb_section", report_id=report_id, sid=sid))
        except rb.BuilderError as exc:
            flash(str(exc), "error")
    cfg = s["config"]
    if request.args.get("parent_id"):
        cfg = dict(cfg, parent_id=request.args["parent_id"])
    ts = rb.TicketSet(db, rb.unfiltered(cfg)) if s["type"] not in rb.NO_TICKETS else None
    parents = _parents()
    filters = rb.filters_of(cfg) if not request.args.get("parent_id") else []
    filters += [{"key": "", "op": "is", "values": []}] * (rb.MAX_FILTERS - len(filters))
    sources = list(cfg.get("sources") or [])
    sources += [{"parent_id": "", "field_key": ""}] * (rb.MAX_SOURCES - len(sources))
    parent_fields = {}
    if s["type"] == "tally":
        parent_fields = {str(pm["_id"]): rb.option_fields(rb.main_screen(rb.screens_of(db, pm["_id"])))
                         for pm in parents}
    return render_template("tools/rb_settings.html", **_ctx(
        report=report, s=s, cfg=cfg, ts=ts, parents=parents,
        kpis=rb.INC_KPIS if s["type"] == "incidents" else rb.KPIS,
        options=rb.option_fields(ts.screen) if ts and ts.ok else [],
        columns=rb.column_fields(ts.screen) if ts and ts.ok else [], column_label=rb.column_label,
        dates=rb.date_fields(ts.screen) if ts and ts.ok else [],
        numbers=rb.number_fields(ts.screen) if ts and ts.ok else [],
        filters=filters, filter_ops=rb.FILTER_OPS, count_basis=rb.COUNT_BASIS, tally_basis=rb.TALLY_BASIS,
        sources=sources, parent_fields=parent_fields,
        page_title="Settings · " + s["title"]["value"]))


@bp.route("/reports/<report_id>/timeline/<record_id>")
@builder_required
def rb_timeline(report_id, record_id):
    report = _report(report_id)
    p = rb.stored_period(report)
    if request.args.get("all") == "1":
        items = rb.timeline(get_db(), record_id)
    else:
        items = rb.timeline(get_db(), record_id, p["start"], p["end"])
    return jsonify({"items": items, "period": p["label"]})


@bp.route("/reports/md-preview", methods=["POST"])
@builder_required
def rb_md_preview():
    return jsonify({"html": rb.md_html(request.form.get("text", ""))})


# ------------------------------------------------------------------ preview, generate, finals
@bp.route("/reports/<report_id>/preview")
@builder_required
def rb_preview(report_id):
    report = _report(report_id)
    return render_template("tools/rb_final.html", **rb.render_context(report, _app_name()), draft=True)


@bp.route("/reports/<report_id>/generate", methods=["POST"])
@builder_required
def rb_generate(report_id):
    db = get_db()
    report = _report(report_id)
    if request.form.get("confirm") != "1":
        flash("Tick the box to confirm you have reviewed the report.", "error")
        return redirect(url_for("tools.rb_report", report_id=report_id) + "#generate")
    final = rb.generate(db, report, current_user.username, _app_name())
    flash("Final report %s · final %d generated." % (report["ref"], final["final"]), "success")
    return redirect(url_for("tools.rb_report", report_id=report_id) + "#generate")


def _final(report_id, n):
    db = get_db()
    report = _report(report_id)
    return report, db.rb_finals.find_one({"report_id": report["_id"], "final": n}) or abort(404)


def _final_allowed():
    if not (can_build(current_user) or features.allowed(current_user, get_db(), "reports")):
        abort(403)


@bp.route("/reports/<report_id>/final/<int:n>")
@login_required
def rb_final(report_id, n):
    _final_allowed()
    _, final = _final(report_id, n)
    return final["html"]


@bp.route("/reports/<report_id>/final/<int:n>/download")
@login_required
def rb_final_download(report_id, n):
    _final_allowed()
    report, final = _final(report_id, n)
    name = "%s-final-%d.html" % (report["ref"], n)
    return Response(final["html"], mimetype="text/html",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % name})


@bp.route("/reports/<report_id>/final/<int:n>/pdf")
@login_required
def rb_final_pdf(report_id, n):
    from ..rb_pdf import build_pdf

    _final_allowed()
    report, final = _final(report_id, n)
    snap = dict(report, sections=final["sections"], title=final["title"], period=final["period"])
    data = build_pdf(snap, _app_name())
    name = "%s-final-%d.pdf" % (report["ref"], n)
    return Response(data, mimetype="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % name})
