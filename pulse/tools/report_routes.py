"""Tools > Report builder: monthly, weekly and custom reports, filled from data, edited by people."""
import copy
import re
from functools import wraps
from urllib.parse import parse_qsl

from flask import (Response, abort, current_app, flash, jsonify, redirect, render_template, request,
                   url_for)
from flask_login import current_user, login_required
from werkzeug.datastructures import MultiDict

from .. import features
from .. import report_builder as rb
from ..db import get_db
from ..menus import MenuRepository
from ..rbac import SUPER_ADMIN, is_super_admin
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
    kw.setdefault("states", dict(rb.STATES))
    kw.setdefault("is_admin", is_super_admin(current_user))
    return kw


def _builders():
    """Active people who can work on reports (for the section owner list)."""
    db = get_db()
    roles = set(features.allowed_roles(db, FEATURE)) | {SUPER_ADMIN}
    return [{"username": u["username"], "name": u.get("display_name") or u["username"]}
            for u in db.users.find({"active": True, "role": {"$in": list(roles)}}).sort("username_lower", 1)]


def _layout_admin(report):
    """The layout is changed by Super Admins only; reports keep their fixed sections."""
    if not report.get("layout") or not is_super_admin(current_user):
        abort(403)


def _back(report, sid=None):
    if sid:
        return redirect(url_for("tools.rb_section", report_id=report["_id"], sid=sid))
    if report.get("layout"):
        return redirect(url_for("tools.rb_layout"))
    return redirect(url_for("tools.rb_report", report_id=report["_id"]))


# ------------------------------------------------------------------ list and new
@bp.route("/reports")
@builder_required
def rb_list():
    db = get_db()
    from .. import reports_hub as hub

    d_from, d_to, since, until, err = hub.date_range(request.args.get("from", ""), request.args.get("to", ""))
    if err:
        flash(err, "info")
    f = {"q": request.args.get("q", ""), "kind": request.args.get("kind", ""), "state": request.args.get("state", ""),
         "from": d_from.isoformat(), "to": d_to.isoformat()}
    rows = rb.list_reports(db, f["q"], f["kind"], f["state"], since=since, until=until)
    return render_template("tools/rb_list.html", **_ctx(rows=rows, f=f, kinds=sorted(rb.KINDS, key=lambda k: k[1].lower()),
                                                        progress=lambda r: rb.child_progress(db, r),
                                                        can_delete=rb.can_delete, page_title="Report builder"))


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
            doc = rb.create(db, kind, p, current_user.username)
            if doc.get("existing"):
                flash("There is already a report for %s (%s). Opened it: work on its sections."
                      % (p["label"], doc["ref"]), "info")
            else:
                flash("%s is ready. Open a ticket type to add its sections (saved templates were applied "
                      "for %s)." % (doc["ref"], p["label"]), "success")
            return redirect(url_for("tools.rb_report", report_id=doc["_id"]))
        except rb.BuilderError as exc:
            error = str(exc)
    p = None
    try:
        p = rb.period(kind)
    except rb.BuilderError:
        pass
    recent = rb.list_reports(db, limit=12)
    return render_template("tools/rb_new.html", **_ctx(kinds=rb.KINDS, kind=kind, p=p, error=error, recent=recent,
                                                       form=form, progress=lambda r: rb.child_progress(db, r),
                                                       page_title="New report"))


# ------------------------------------------------------------------ one report
@bp.route("/reports/<report_id>")
@builder_required
def rb_report(report_id):
    db = get_db()
    report = _report(report_id)
    if report.get("layout"):
        return redirect(url_for("tools.rb_layout"))
    kids = [dict(k, info=rb.child_info(report, str(k["_id"])), has_tpl=bool(rb.child_template(db, str(k["_id"]))))
            for k in rb.children(db)]
    legacy = [x for x in report["sections"] if not x.get("child")]
    return render_template("tools/rb_children.html", **_ctx(
        report=report, p=rb.stored_period(report), kids=kids, legacy=legacy, child_states=rb.CHILD_STATES,
        prog=rb.child_progress(db, report), can_delete=rb.can_delete(report, current_user),
        page_title=report["title"]))


def _child(pid):
    return next((k for k in rb.children(get_db()) if str(k["_id"]) == pid), None) or abort(404)


@bp.route("/reports/<report_id>/c/<pid>", methods=["GET", "POST"])
@builder_required
def rb_child(report_id, pid):
    """One ticket type of a report: its time range, its sections (each a query + a table), its
    template, and "complete"."""
    db = get_db()
    report = _report(report_id)
    if report.get("layout"):
        abort(404)
    kid = _child(pid)
    me = current_user.username
    here = url_for("tools.rb_child", report_id=report_id, pid=pid)
    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "range":
                first, last = rb._local_day(request.form.get("from", "")), rb._local_day(request.form.get("to", ""))
                if not first or not last:
                    raise rb.BuilderError("Pick both dates.")
                n = rb.set_child_range(db, report, pid, first, last, me)
                flash("Time range set to %s – %s.%s" % (first.strftime("%d %b %Y"), last.strftime("%d %b %Y"),
                      " %d section%s ran again with it." % (n, "" if n == 1 else "s") if n else ""), "success")
            elif action == "reset_range":
                p = rb.stored_period(report)
                n = rb.set_child_range(db, report, pid, p["first"], p["last"], me)
                flash("Time range is the report period again (%s)." % p["label"], "success")
            elif action == "add":
                title = (request.form.get("title") or "").strip()
                if not title:
                    raise rb.BuilderError("Give the section a name.")
                sec = rb.add_section(db, report, pid, title, me)
                flash("“%s” added. Build its query, search, then tick the tickets for its table." % title, "success")
                return redirect(url_for("tools.rb_find", report_id=report_id, sid=sec["id"], table="tickets"))
            elif action.startswith("delete:"):
                sec = _section(report, action[7:])
                if sec.get("child") != pid:
                    abort(404)
                rb.remove_section(db, report, sec["id"], me)
                flash("Section “%s” deleted." % sec["title"]["value"], "success")
            elif action in ("complete", "reopen"):
                rb.mark_child(db, report, pid, action == "complete", me)
                flash("%s marked complete." % kid["name"] if action == "complete" else "%s reopened." % kid["name"],
                      "success")
            elif action == "save_tpl":
                n = rb.save_child_template(db, report, pid, me)
                flash("Template saved with %d section%s. New reports start %s with them, run for their own "
                      "time range." % (n, "" if n == 1 else "s", kid["name"]), "success")
            elif action == "use_tpl":
                n = rb.apply_child_template(db, report, pid, me)
                flash("%d section%s added from the template, run for this time range." % (n, "" if n == 1 else "s"),
                      "success")
        except rb.BuilderError as exc:
            flash(str(exc), "error")
        return redirect(here)
    report = _report(report_id)
    tpl = rb.child_template(db, pid)
    return render_template("tools/rb_child.html", **_ctx(
        report=report, p=rb.stored_period(report), kid=kid, info=rb.child_info(report, pid), tpl=tpl,
        child_states=rb.CHILD_STATES, kids=[dict(k, info=rb.child_info(report, str(k["_id"]))) for k in rb.children(db)],
        page_title="%s · %s" % (kid["name"], report["title"])))


@bp.route("/reports/layout")
@builder_required
def rb_layout():
    if not is_super_admin(current_user):
        abort(403)
    report = rb.get_layout(get_db())
    return render_template("tools/rb_report.html", **_ctx(
        report=report, p=rb.stored_period(report), edited=rb.edited_count, types=rb.TYPES, parents=_parents(),
        prog=rb.progress(report), changed=rb.changed_since_generated, can_delete=False, layout=True,
        page_title="Report layout"))


def _structure(report, what):
    try:
        rb.store_structure(get_db(), report, current_user.username, expect_version=int(request.form.get("version", -1)))
        return True
    except (rb.BuilderError, ValueError) as exc:
        flash(str(exc), "error")
        return False


@bp.route("/reports/<report_id>/title", methods=["POST"])
@builder_required
def rb_title(report_id):
    report = _report(report_id)
    if report.get("layout"):
        abort(403)
    title = (request.form.get("title") or "").strip()
    if title:
        rb.set_title(get_db(), report, title, current_user.username)
        flash("Saved.", "success")
    return redirect(url_for("tools.rb_report", report_id=report_id))


@bp.route("/reports/<report_id>/sections/add", methods=["POST"])
@builder_required
def rb_add_section(report_id):
    db = get_db()
    report = _report(report_id)
    _layout_admin(report)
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
        if _structure(report, "Added section"):
            flash("Section added to the layout. New reports get it; use Settings to narrow it (for example by entity).",
                  "success")
            return redirect(url_for("tools.rb_section", report_id=report_id, sid=s["id"]))
    except rb.BuilderError as exc:
        flash(str(exc), "error")
    return redirect(url_for("tools.rb_layout"))


@bp.route("/reports/<report_id>/sections/<sid>/move", methods=["POST"])
@builder_required
def rb_move(report_id, sid):
    report = _report(report_id)
    _layout_admin(report)
    _section(report, sid)
    rb.move_section(report, sid, -1 if request.form.get("dir") == "up" else 1)
    _structure(report, "Reordered sections")
    return redirect(url_for("tools.rb_layout"))


@bp.route("/reports/<report_id>/sections/<sid>/delete", methods=["POST"])
@builder_required
def rb_delete_section(report_id, sid):
    report = _report(report_id)
    _layout_admin(report)
    s = _section(report, sid)
    report["sections"] = [x for x in report["sections"] if x["id"] != sid]
    if _structure(report, "Removed section"):
        flash("“%s” removed from the layout. Reports already started keep it." % s["title"]["value"], "success")
    return redirect(url_for("tools.rb_layout"))


@bp.route("/reports/<report_id>/refresh", methods=["POST"])
@builder_required
def rb_refresh(report_id):
    db = get_db()
    report = _report(report_id)
    sid = request.form.get("sid") or None
    if sid:
        s = _section(report, sid)
        try:
            if request.form.get("rev"):
                rb.apply_form(s, request.form)
            rb.refresh_section(db, report, s, current_user.username, _rev())
            flash("Section refreshed from data. Values people changed were kept.", "success")
        except rb.BuilderError as exc:
            flash(str(exc), "error")
        return redirect(url_for("tools.rb_section", report_id=report_id, sid=sid))
    n = rb.refresh(db, report, current_user.username)
    flash("%d sections refreshed from data. Values people changed were kept." % n, "success")
    return _back(report)


@bp.route("/reports/<report_id>/delete", methods=["POST"])
@builder_required
def rb_delete(report_id):
    report = _report(report_id)
    if not rb.can_delete(report, current_user):
        abort(403)
    rb.delete(get_db(), report)
    flash("%s (%s) deleted." % (report["ref"], report["period"]["label"]), "success")
    return redirect(url_for("tools.rb_list"))


# ------------------------------------------------------------------ one section
def _rev():
    try:
        return int(request.form.get("rev", ""))
    except ValueError:
        return None


@bp.route("/reports/<report_id>/s/<sid>", methods=["GET", "POST"])
@builder_required
def rb_section(report_id, sid):
    db = get_db()
    report = _report(report_id)
    if report.get("layout") and not is_super_admin(current_user):
        abort(403)
    s = _section(report, sid)
    child = s.get("child")
    if request.method == "POST":
        action = request.form.get("action", "save")
        if action == "delete_section" and child:
            rb.remove_section(db, report, sid, current_user.username)
            flash("Section “%s” deleted." % s["title"]["value"], "success")
            return redirect(url_for("tools.rb_child", report_id=report_id, pid=child))
        before = copy.deepcopy(s.get("content") or {})
        rb.apply_form(s, request.form)
        what = "Edited"
        if rb.remap_columns(db, s, request.form, rb.stored_period(report)):
            what = "Changed column fields"
        rb.recalc(s, rb.stored_period(report), before)
        try:
            if action.startswith("addrow:"):
                rb.add_row(s, action[7:])
            elif action.startswith("addticket"):
                rb.add_ticket(db, s, request.form.get("ticket_number", ""), rb.stored_period(report), action[10:])
            elif action.startswith("addcol:"):
                tn = action[7:]
                rb.add_column(db, s, tn, request.form.get("t_%s_newcol" % tn, ""), rb.stored_period(report))
                what = "Added a column"
            elif action.startswith("delcol:"):
                _, tn, j = action.split(":", 2)
                rb.remove_column(s, tn, int(j) if j.isdigit() else -1)
                what = "Removed a column"
            elif action == "addseries":
                rb.add_series(s)
            elif action.startswith("remove:"):
                _, table, row_id = action.split(":", 2)
                rb.remove_row(s, table, row_id)
            elif action == "owner":
                s["owner"] = request.form.get("owner", "") if request.form.get("owner", "") in \
                    {u["username"] for u in _builders()} else ""
                what = "Owner: %s" % (_name(s["owner"]) or "nobody")
        except rb.BuilderError as exc:
            flash(str(exc), "error")
        try:
            if action.startswith("find:"):
                rb.store_section(db, report, s, current_user.username, what, _rev())
                return redirect(url_for("tools.rb_find", report_id=report_id, sid=sid, table=action[5:]))
            if action == "generate" and not report.get("layout"):
                rb.generate_section(db, report, s, current_user.username, _rev())
                flash("“%s” generated (version %d). The report now shows this version." %
                      (s["title"]["value"], s["final"]["n"]), "success")
            else:
                rb.store_section(db, report, s, current_user.username, what, _rev(), touch=action != "owner")
                rb.sync_layout_grid(db, report, s)
                if action == "save":
                    flash("Saved.", "success")
                elif action == "next":
                    ids = [x["id"] for x in report["sections"] if x.get("child") == child]
                    i = ids.index(sid)
                    if i + 1 < len(ids):
                        return redirect(url_for("tools.rb_section", report_id=report_id, sid=ids[i + 1]))
                    if child:
                        return redirect(url_for("tools.rb_child", report_id=report_id, pid=child))
                    return _back(report)
        except rb.BuilderError as exc:
            flash(str(exc), "error")
        return redirect(url_for("tools.rb_section", report_id=report_id, sid=sid) + (request.form.get("anchor") or ""))
    ts = rb.TicketSet(db, s["config"]) if s["type"] not in rb.NO_TICKETS else None
    ids = [x["id"] for x in report["sections"] if x.get("child") == child]
    kid = next((k for k in rb.children(db) if str(k["_id"]) == child), None) if child else None
    return render_template("tools/rb_section.html", **_ctx(
        child=child, kid=kid, info=rb.child_info(report, child) if child else None,
        nav=[x for x in report["sections"] if x.get("child") == child],
        report=report, s=s, ts=ts, p=rb.stored_period(report), edited=rb.edited_count, layout=report.get("layout"),
        prev_id=ids[ids.index(sid) - 1] if ids.index(sid) > 0 else None,
        next_id=ids[ids.index(sid) + 1] if ids.index(sid) + 1 < len(ids) else None,
        svg=rb.chart_svg, legend=rb.legend, chart_types=rb.CHART_TYPES, md=rb.md_html, totals_row=rb.totals_row,
        table_kind=rb.table_kind, table_notes=rb.table_notes, state_colour=rb.state_colour,
        sources=[ts_.parent["name"] for ts_, _ in rb.tally_sources(db, s["config"])] if s["type"] == "tally" else [],
        builders=_builders(), changed=rb.changed_since_generated(s), col_choices=rb.column_choices(db, s), tips=rb.gaps(dict(report, sections=[s])),
        history=rb.section_versions(db, report["_id"], sid)[:30],
        page_title=s["title"]["value"]))


@bp.route("/reports/<report_id>/s/<sid>/find/<table>", methods=["GET", "POST"])
@builder_required
def rb_find(report_id, sid, table):
    """Pick tickets for a section's table with a query: a date range (required, the report
    period by default) and field conditions; then tick the ones to add."""
    db = get_db()
    report = _report(report_id)
    if report.get("layout") and not is_super_admin(current_user):
        abort(403)
    s = _section(report, sid)
    p = rb.stored_period(report)
    back = url_for("tools.rb_section", report_id=report_id, sid=sid)
    try:
        t = rb._list_table(s, table)
    except rb.BuilderError as exc:
        flash(str(exc), "error")
        return redirect(back)
    child = s.get("child")
    rng = None
    if child:
        info = rb.child_info(report, child)
        rng = (info["first"], info["last"])
    if request.method == "POST":
        before = copy.deepcopy(s.get("content") or {})
        try:
            if child:     # the section keeps its query: it runs again when the time range changes
                args = MultiDict(parse_qsl(request.form.get("qs", ""), keep_blank_values=True))
                _, spec = rb.find_query(db, s, args, p, rng)
                s["config"]["query"] = {"date_key": spec["date_key"], "conditions": spec["conditions"]}
            n = rb.add_tickets(db, s, table, request.form.getlist("pick"), p)
            rb.recalc(s, p, before)
            if n or child:
                rb.store_section(db, report, s, current_user.username, "Added %d ticket%s" % (n, "" if n == 1 else "s"),
                                 _rev())
            flash("%d ticket%s added." % (n, "" if n == 1 else "s") if n else "No new tickets picked.",
                  "success" if n else "info")
        except rb.BuilderError as exc:
            flash(str(exc), "error")
        return redirect(back + "#t-" + table)
    o = rb.find_options(db, s)
    rows, total, error, spec = [], None, None, None
    try:
        args = request.args if (request.args.get("run") or not child) else rb.section_query_args(s)
        q, spec = rb.find_query(db, s, args, p, rng)
        if not spec["cols"]:
            spec["cols"] = [k for k in t["keys"] if k in dict(o["columns"])][:8]
        order = {k: n for n, k in enumerate(t["keys"])}     # the table's column order first
        spec["cols"].sort(key=lambda k: order.get(k, len(order)))
        if request.args.get("run"):
            rows, total = rb.find_tickets(db, s, q, spec["cols"])
    except rb.BuilderError as exc:
        error = str(exc)
        spec = spec or {"date_key": "created", "from": p["first"], "to": p["last"], "conditions": [], "cols": t["keys"]}
    conds = list(spec["conditions"]) + [{"key": "", "op": "is", "values": []}] * (rb.MAX_CONDITIONS - len(spec["conditions"]))
    in_table = {x.get("record_id") for x in t["rows"]}
    return render_template("tools/rb_find.html", **_ctx(
        report=report, s=s, table=table, t=t, p=p, o=o, spec=spec, conds=conds, rows=rows, total=total, error=error,
        in_table=in_table, max_find=rb.MAX_FIND, col_label=dict(o["columns"]), child=child, rng=rng,
        qs=request.query_string.decode("utf-8", "replace"),
        page_title="Find tickets · " + s["title"]["value"]))


@bp.route("/reports/<report_id>/s/<sid>/versions/<int:rev>")
@builder_required
def rb_section_version(report_id, sid, rev):
    db = get_db()
    report = _report(report_id)
    _section(report, sid)
    v = rb.section_version(db, report["_id"], sid, rev) or abort(404)
    snap = dict(report, sections=[dict(v["section"], hidden=False)])
    return render_template("tools/rb_final.html", **rb.render_context(snap, _app_name()),
                           draft=True, draft_note="Version %d of this section" % rev)


@bp.route("/reports/<report_id>/s/<sid>/versions/<int:rev>/restore", methods=["POST"])
@builder_required
def rb_section_restore(report_id, sid, rev):
    report = _report(report_id)
    s = _section(report, sid)
    try:
        rb.restore_section(get_db(), report, s, rev, current_user.username)
        flash("Version %d restored as version %d." % (rev, s["rev"]), "success")
    except rb.BuilderError as exc:
        flash(str(exc), "error")
    return redirect(url_for("tools.rb_section", report_id=report_id, sid=sid))


@bp.route("/reports/<report_id>/s/<sid>/settings", methods=["GET", "POST"])
@builder_required
def rb_settings(report_id, sid):
    db = get_db()
    report = _report(report_id)
    _layout_admin(report)
    s = _section(report, sid)
    if request.method == "POST":
        try:
            rb.apply_settings(db, s, request.form)
            rb.refresh_section(db, report, s, current_user.username)
            flash("Settings saved and the section refilled from data. New reports use these settings.", "success")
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


# ------------------------------------------------------------------ the whole report: view and download
def _view_allowed():
    if not (can_build(current_user) or features.allowed(current_user, get_db(), "reports")):
        abort(403)


@bp.route("/reports/<report_id>/view")
@login_required
def rb_view(report_id):
    _view_allowed()
    report = _report(report_id)
    sid = request.args.get("sid")
    if sid:   # one section: its current draft, as it will look in the report
        s = _section(report, sid)
        one = dict(report, sections=[rb.for_output(dict(s, hidden=False))])
        note = "" if s.get("state") == "generated" and not rb.changed_since_generated(s) else "Draft of this section"
        return render_template("tools/rb_final.html", **rb.render_context(one, _app_name()),
                               draft=bool(note), draft_note=note, one_section=True)
    child = request.args.get("child") or None
    db = get_db()
    if child:
        kid = _child(child)
        note = "" if rb.child_info(report, child)["state"] == "complete" else "%s is not marked complete yet" % kid["name"]
    else:
        pg = rb.child_progress(db, report)
        note = "" if pg["complete"] == pg["total"] else \
            "%d of %d ticket types marked complete" % (pg["complete"], pg["total"])
    return render_template("tools/rb_final.html", **rb.render_context(rb.ordered(db, rb.compiled(report), child),
                                                                      _app_name()),
                           draft=bool(note), draft_note=note)


@bp.route("/reports/<report_id>/pdf")
@login_required
def rb_pdf(report_id):
    from ..rb_pdf import build_pdf

    _view_allowed()
    report = _report(report_id)
    child = request.args.get("child") or None
    if child:
        _child(child)
    data = build_pdf(rb.ordered(get_db(), rb.compiled(report), child), _app_name())
    return Response(data, mimetype="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="%s-%s.pdf"'
                             % (report["ref"], re.sub(r"[^A-Za-z0-9]+", "-", report["period"]["label"]).strip("-"))})


@bp.route("/reports/<report_id>/download")
@login_required
def rb_download(report_id):
    _view_allowed()
    report = _report(report_id)
    page = render_template("tools/rb_final.html", **rb.render_context(rb.ordered(get_db(), rb.compiled(report)),
                                                                      _app_name()))
    return Response(page, mimetype="text/html",
                    headers={"Content-Disposition": 'attachment; filename="%s.html"' % report["ref"]})
