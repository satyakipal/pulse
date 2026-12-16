import io
import os
import zipfile
from datetime import timedelta

from flask import (abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_file, url_for)
from flask_login import current_user

from ..audit import AuditRepository, describe_changes
from ..db import get_db, ping
from ..menus import VIEW_CREATE, VIEW_LIST, MenuRepository
from ..rbac import EDITOR, VIEWER, can_edit, role_required
from ..records import RecordRepository
from ..screens import OPTION_CONTROLS, ScreenRepository
from ..util import utcnow
from . import bp

PERIODS = {  # list date filter: key -> (label, days back; 0 = no limit)
    "all": ("All time", 0),
    "7d": ("Last 7 days", 7),
    "1m": ("Last 1 month", 31),
    "3m": ("Last 3 months", 92),
    "1y": ("Last 12 months", 366),
}


def _records() -> RecordRepository:
    return RecordRepository(get_db(), current_app.config["UPLOAD_PATH"])


def _menu_or_404(slug):
    menu = MenuRepository(get_db()).by_slug(slug)
    if menu is None or not menu.get("active", True):
        abort(404)
    return menu


@bp.route("/")
@role_required(VIEWER)
def home():
    tree = MenuRepository(get_db()).tree()
    return render_template("main/home.html", tree=tree, page_title="Home")


@bp.route("/m/<slug>", methods=["GET", "POST"])
@role_required(VIEWER)
def menu(slug):
    menus = MenuRepository(get_db())
    item = _menu_or_404(slug)
    if item.get("parent_id") is None:
        children = [c for c in menus.children(item["_id"]) if c.get("active", True)]
        return render_template("main/parent.html", menu=item, children=children,
                               active_menu=item, page_title=item["name"])
    parent = menus.get(item["parent_id"])
    if parent is None or not parent.get("active", True):
        abort(404)
    screen = ScreenRepository(get_db()).get(item.get("screen_id")) if item.get("screen_id") else None
    if item["view"] == VIEW_CREATE and screen:
        return _create_view(item, parent, screen)
    if item["view"] == VIEW_LIST and screen:
        return _list_view(item, parent, screen)
    return render_template("main/placeholder.html", menu=item, parent=parent,
                           active_menu=item, page_title=item["name"])


def _create_view(item, parent, screen):
    if not can_edit(current_user):
        abort(403)
    records = _records()
    values, errors = {}, {}
    if request.method == "POST":
        data, errors, uploads = records.validate(screen, request.form, request.files)
        if not errors:
            record = records.create(screen, data, uploads, current_user)
            AuditRepository(get_db()).log(screen, record, current_user, "created",
                                          describe_changes(screen, {}, record["data"]))
            flash("%s %s saved." % (screen["record_label"], record["number"]), "success")
            return redirect(url_for("main.record", screen_slug=screen["slug"],
                                    record_id=str(record["_id"])))
        values = request.form.to_dict()
        flash("Fix the highlighted fields and save again.", "error")
    list_menu = MenuRepository(get_db()).for_screen(screen["_id"], VIEW_LIST)
    return render_template("main/form.html", screen=screen, menu=item, parent=parent,
                           active_menu=item, record=None, values=values, errors=errors,
                           numbers=_previews(records, screen), list_menu=list_menu,
                           mode="create", page_title=item["name"])


def _previews(records, screen):
    return {f["key"]: records.preview_number(screen, f)
            for f in ScreenRepository.fields(screen) if f["control"] == "auto_number"}


def _list_view(item, parent, screen):
    columns = ScreenRepository(get_db()).list_columns(screen)
    filter_fields = [f for f in ScreenRepository.fields(screen)
                     if f.get("searchable") and f["control"] in OPTION_CONTROLS]
    filters = {f["key"]: request.args.get(f["key"], "") for f in filter_fields}
    q = request.args.get("q", "")
    page = max(request.args.get("page", 1, type=int), 1)
    period = request.args.get("period", "all")
    if period not in PERIODS:
        period = "all"
    since = utcnow() - timedelta(days=PERIODS[period][1]) if PERIODS[period][1] else None
    records = _records()
    rows, total = records.search(screen, q, filters, page, since=since)
    hint_fields = [f["label"] for f in ScreenRepository.fields(screen)
                   if f.get("searchable") and f["control"] not in OPTION_CONTROLS + ("file",)][:2]
    search_hint = "Search " + (" or ".join(hint_fields) if hint_fields else screen["record_label"].lower() + "s") + "…"
    create_menu = MenuRepository(get_db()).for_screen(screen["_id"], VIEW_CREATE)
    return render_template("main/list.html", screen=screen, menu=item, parent=parent,
                           active_menu=item, columns=columns, rows=rows, total=total,
                           q=q, filters=filters, filter_fields=filter_fields, page=page,
                           period=period, periods=PERIODS, search_hint=search_hint,
                           page_size=25, create_menu=create_menu, page_title=item["name"])


@bp.route("/s/<screen_slug>/r/<record_id>", methods=["GET", "POST"])
@role_required(VIEWER)
def record(screen_slug, record_id):
    screen = ScreenRepository(get_db()).by_slug(screen_slug)
    if screen is None:
        abort(404)
    records = _records()
    doc = records.get(screen, record_id)
    if doc is None:
        abort(404)
    menus = MenuRepository(get_db())
    list_menu = menus.for_screen(screen["_id"], VIEW_LIST)
    parent = menus.get(list_menu["parent_id"]) if list_menu else None
    values, errors = {}, {}
    if request.method == "GET":
        AuditRepository(get_db()).mark_record_read(current_user.doc["_id"], doc["_id"])
    if request.method == "POST":
        if not can_edit(current_user):
            abort(403)
        data, errors, uploads = records.validate(screen, request.form, request.files, doc)
        if not errors:
            before = dict(doc.get("data", {}))
            records.update(screen, doc, data, uploads, current_user)
            changes = describe_changes(screen, before, doc["data"])
            if changes:
                AuditRepository(get_db()).log(screen, doc, current_user, "updated", changes)
            flash("%s %s updated." % (screen["record_label"], doc["number"]), "success")
            return redirect(url_for("main.record", screen_slug=screen_slug, record_id=record_id))
        values = request.form.to_dict()
        flash("Fix the highlighted fields and save again.", "error")
    return render_template("main/form.html", screen=screen, menu=list_menu, parent=parent,
                           active_menu=list_menu, record=doc, values=values, errors=errors,
                           numbers={}, list_menu=list_menu,
                           record_files=bool(records.files(screen, doc)),
                           activity=AuditRepository(get_db()).for_record(doc["_id"])[:20],
                           mode="edit" if can_edit(current_user) and request.args.get("mode") != "view" else "view",
                           page_title="%s %s" % (screen["record_label"], doc["number"]))


def _record_or_404(screen_slug, record_id):
    screen = ScreenRepository(get_db()).by_slug(screen_slug)
    doc = _records().get(screen, record_id) if screen else None
    if doc is None:
        abort(404)
    return screen, doc


@bp.route("/s/<screen_slug>/r/<record_id>/file/<key>")
@role_required(VIEWER)
def download(screen_slug, record_id, key):
    screen, doc = _record_or_404(screen_slug, record_id)
    records = _records()
    match = [(f, m) for f, m in records.files(screen, doc) if f["key"] == key]
    path = records.file_path(match[0][1]) if match else None
    if path is None:
        abort(404)
    meta = match[0][1]
    return send_file(path, as_attachment=True, download_name=meta["stored_name"],
                     mimetype=meta.get("content_type") or None)


@bp.route("/s/<screen_slug>/r/<record_id>/files.zip")
@role_required(VIEWER)
def download_all(screen_slug, record_id):
    """All attachments of a record in one zip (a single file is sent as is)."""
    screen, doc = _record_or_404(screen_slug, record_id)
    records = _records()
    files = [(m, records.file_path(m)) for _, m in records.files(screen, doc)]
    files = [(m, p) for m, p in files if p]
    if not files:
        abort(404)
    if len(files) == 1:
        meta, path = files[0]
        return send_file(path, as_attachment=True, download_name=meta["stored_name"],
                         mimetype=meta.get("content_type") or None)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for meta, path in files:
            zf.write(path, meta["stored_name"])
    buf.seek(0)
    return send_file(buf, as_attachment=True, mimetype="application/zip",
                     download_name="%s_files.zip" % doc["number"])


@bp.route("/s/<screen_slug>/r/<record_id>/report.pdf")
@role_required(VIEWER)
def report_pdf(screen_slug, record_id):
    """Printable report of the record: every field grouped by tab, plus the audit trail."""
    from ..reports import build_record_pdf

    screen, doc = _record_or_404(screen_slug, record_id)
    pdf = build_record_pdf(screen, doc, current_app.config["PULSE"]["app"]["name"],
                           current_user.display_name)
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name="%s_Report.pdf" % doc["number"])


@bp.route("/s/<screen_slug>/r/<record_id>/delete", methods=["POST"])
@role_required(EDITOR)
def delete_record(screen_slug, record_id):
    screen, doc = _record_or_404(screen_slug, record_id)
    _records().delete(doc, current_user)
    AuditRepository(get_db()).log(screen, doc, current_user, "deleted")
    flash("%s %s deleted." % (screen["record_label"], doc["number"]), "success")
    list_menu = MenuRepository(get_db()).for_screen(screen["_id"], VIEW_LIST)
    return redirect(url_for("main.menu", slug=list_menu["slug"]) if list_menu else url_for("main.home"))


# ---------------- Notifications ----------------

@bp.route("/notifications")
@role_required(VIEWER)
def notifications():
    groups = AuditRepository(get_db()).recent_groups(current_user.doc["_id"], limit=300)
    return render_template("main/notifications.html", groups=groups, page_title="Notifications")


@bp.route("/notifications/open/<record_id>")
@role_required(VIEWER)
def open_notification(record_id):
    """Go to the record and mark all of its notifications read."""
    from ..util import oid

    audit = AuditRepository(get_db())
    rid = oid(record_id)
    if rid is None:
        abort(404)
    audit.mark_record_read(current_user.doc["_id"], rid)
    rec = get_db().records.find_one({"_id": rid})
    screen = ScreenRepository(get_db()).get(rec["screen_id"]) if rec else None
    if rec is None or screen is None or rec.get("deleted"):
        flash("That record has been deleted. Its history is in the Audit Trail.", "info")
        return redirect(url_for("main.audit_trail", q=(rec or {}).get("number", "")))
    return redirect(url_for("main.record", screen_slug=screen["slug"], record_id=record_id,
                            mode="view"))


@bp.route("/notifications/read-all", methods=["POST"])
@role_required(VIEWER)
def read_all_notifications():
    n = AuditRepository(get_db()).mark_all_read(current_user.doc["_id"])
    flash("Marked %d notification%s as read." % (n, "" if n == 1 else "s"), "success")
    target = request.form.get("next") or ""
    return redirect(target if target.startswith("/") and not target.startswith("//")
                    else url_for("main.notifications"))


# ---------------- Audit trail ----------------

@bp.route("/audit")
@role_required(VIEWER)
def audit_trail():
    from datetime import datetime

    from ..audit import ACTION_LABELS, PAGE_SIZE

    def parse(name):
        raw = request.args.get(name, "")
        try:
            return datetime.strptime(raw, "%Y-%m-%d") if raw else None
        except ValueError:
            flash("Dates must look like 2026-12-31.", "error")
            return None

    date_from, date_to = parse("from"), parse("to")
    q = request.args.get("q", "")
    username = request.args.get("user", "")
    action = request.args.get("action", "")
    page = max(request.args.get("page", 1, type=int), 1)
    rows, total = AuditRepository(get_db()).search(date_from, date_to, q, username, action, page)
    users = sorted(get_db().audit.distinct("username"))
    return render_template("main/audit.html", rows=rows, total=total, page=page,
                           page_size=PAGE_SIZE, q=q, user=username, action=action,
                           date_from=request.args.get("from", ""),
                           date_to=request.args.get("to", ""), users=users,
                           action_labels=ACTION_LABELS, page_title="Audit Trail")


@bp.route("/healthz")
def healthz():
    ok = ping()
    return jsonify(status="ok" if ok else "degraded", mongo=ok), (200 if ok else 503)
