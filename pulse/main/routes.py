import os

from flask import (abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_file, url_for)
from flask_login import current_user

from ..db import get_db, ping
from ..menus import VIEW_CREATE, VIEW_LIST, MenuRepository
from ..rbac import VIEWER, can_edit, role_required
from ..records import RecordRepository
from ..screens import OPTION_CONTROLS, ScreenRepository
from . import bp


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
    rows, total = _records().search(screen, q, filters, page)
    create_menu = MenuRepository(get_db()).for_screen(screen["_id"], VIEW_CREATE)
    return render_template("main/list.html", screen=screen, menu=item, parent=parent,
                           active_menu=item, columns=columns, rows=rows, total=total,
                           q=q, filters=filters, filter_fields=filter_fields, page=page,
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
    if request.method == "POST":
        if not can_edit(current_user):
            abort(403)
        data, errors, uploads = records.validate(screen, request.form, request.files, doc)
        if not errors:
            records.update(screen, doc, data, uploads, current_user)
            flash("%s %s updated." % (screen["record_label"], doc["number"]), "success")
            return redirect(url_for("main.record", screen_slug=screen_slug, record_id=record_id))
        values = request.form.to_dict()
        flash("Fix the highlighted fields and save again.", "error")
    return render_template("main/form.html", screen=screen, menu=list_menu, parent=parent,
                           active_menu=list_menu, record=doc, values=values, errors=errors,
                           numbers={}, list_menu=list_menu,
                           mode="edit" if can_edit(current_user) else "view",
                           page_title="%s %s" % (screen["record_label"], doc["number"]))


@bp.route("/s/<screen_slug>/r/<record_id>/file/<key>")
@role_required(VIEWER)
def download(screen_slug, record_id, key):
    screen = ScreenRepository(get_db()).by_slug(screen_slug)
    records = _records()
    doc = records.get(screen, record_id) if screen else None
    meta = (doc or {}).get("data", {}).get(key)
    if not isinstance(meta, dict) or "path" not in meta:
        abort(404)
    root = os.path.realpath(current_app.config["UPLOAD_PATH"])
    path = os.path.realpath(os.path.join(root, meta["path"]))
    if not path.startswith(root + os.sep) or not os.path.isfile(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=meta["stored_name"],
                     mimetype=meta.get("content_type") or None)


@bp.route("/healthz")
def healthz():
    ok = ping()
    return jsonify(status="ok" if ok else "degraded", mongo=ok), (200 if ok else 503)
