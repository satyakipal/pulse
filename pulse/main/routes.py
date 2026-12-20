import io
import os
import zipfile
from datetime import timedelta

from flask import (abort, current_app, flash, jsonify, redirect, render_template, request,
                   send_file, url_for)
from flask_login import current_user

from ..audit import AuditRepository, describe_changes
from .. import timefmt
from ..db import get_db, ping
from ..menus import VIEW_CREATE, VIEW_LIST, MenuRepository
from ..paging import (RANGES, SEARCH_CAP, TEXT_WINDOW_DAYS, page_args, paginate,
                      parse_range)
from ..perms import (EDIT, NONE, VIEW, allowed_dashboards, dashboard_allowed, hidden_screens,
                     menu_level, record_level)
from ..rbac import SUPER_ADMIN, VIEWER, role_required
from ..records import RecordRepository
from ..screens import OPTION_CONTROLS, ScreenRepository
from ..util import utcnow
from . import bp

PERIODS = {  # list date filter: key -> (label, days back; 0 = no limit). Years are "y2025".
    "all": ("All time", 0),
    "7d": ("Last 7 days", 7),
    "1m": ("Last 1 month", 31),
    "3m": ("Last 3 months", 92),
    "6m": ("Last 6 months", 183),
    "1y": ("Last 12 months", 366),
}


def _year_options(screen_ids) -> list:
    """("y2025", "2025") for every year from now back to the oldest record's year."""
    this = timefmt.now_local().year
    first = get_db().records.find_one({"screen_id": {"$in": list(screen_ids)}, "deleted": {"$ne": True}},
                                      {"created_at": 1}, sort=[("created_at", 1)])
    oldest = timefmt.to_local(first["created_at"]).year if first and first.get("created_at") else this
    return [("y%d" % y, str(y)) for y in range(this, max(oldest, this - 30) - 1, -1)]


def _time_frame(key: str):
    """(since, until, key) for a list time frame key; unknown keys mean all time."""
    from ..paging import year_bounds

    if key.startswith("y") and key[1:].isdigit():
        since, until = year_bounds(int(key[1:]))
        return since, until, key
    if key not in PERIODS:
        key = "all"
    days = PERIODS[key][1]
    return (utcnow() - timedelta(days=days) if days else None), None, key


def _ledger_links(q: str) -> list:
    """[(parent, ledger menu, url)] for every parent menu the user can open."""
    repo = MenuRepository(get_db())
    out = []
    for parent in repo.parents():
        if not parent.get("active", True) or menu_level(current_user, parent["_id"]) == NONE:
            continue
        ledger = repo.ledger_for(parent)
        if ledger:
            out.append((parent, ledger, url_for("main.menu", slug=ledger["slug"], q=q,
                                                period="y%d" % (timefmt.now_local().year - 1))))
    return out


def _records() -> RecordRepository:
    return RecordRepository(get_db(), current_app.config["UPLOAD_PATH"])


def _visible_screens():
    screens = ScreenRepository(get_db()).all()
    hidden = hidden_screens(current_user, get_db(), [sc["_id"] for sc in screens])
    return [sc for sc in screens if sc["_id"] not in hidden]


def _hidden_screen_ids():
    return list(hidden_screens(current_user, get_db(),
                               [sc["_id"] for sc in ScreenRepository(get_db()).all()]))


def _owner_choices():
    """Active users who can own a record: [(username, display name)], by name."""
    users = get_db().users.find({"active": True}, {"username": 1, "display_name": 1})
    return sorted(((u["username"], u.get("display_name") or u["username"]) for u in users),
                  key=lambda x: x[1].lower())


def _picked_owner(default):
    wanted = (request.form.get("_owner") or "").strip()
    return wanted if wanted in {u for u, _ in _owner_choices()} else default


def _user_name(username):
    doc = get_db().users.find_one({"username": username}, {"display_name": 1})
    return (doc or {}).get("display_name") or username


def _redisplay(screen, data):
    """Form values to show again after a failed save (lists come from the parsed data)."""
    values = request.form.to_dict()
    for f in ScreenRepository.fields(screen):
        if f["control"] in ("multiselect", "multidropdown", "table"):
            values[f["key"]] = data.get(f["key"]) or []
    return values


def _menu_or_404(slug):
    menu = MenuRepository(get_db()).by_slug(slug)
    if menu is None or not menu.get("active", True):
        abort(404)
    return menu


@bp.route("/")
@role_required(VIEWER)
def home():
    """Landing page: the Overview dashboard (or the first dashboard the user may see)."""
    from .. import dashboard

    if not dashboard_allowed(current_user, "overview"):
        mine = allowed_dashboards(current_user)
        return redirect(url_for(mine[0][3]) if mine else url_for("main.my_records"))

    ctx = dashboard.cached(dashboard.overview, get_db(), current_user, request.args)
    if ctx["per"]["error"]:
        flash(ctx["per"]["error"], "error")
    return render_template("main/dash_overview.html", d=ctx, dash="overview",
                           page_title="Dashboard · Overview")


@bp.route("/dashboard/sp-onboarding")
@role_required(VIEWER)
def dashboard_sp():
    from .. import dashboard

    if not dashboard_allowed(current_user, "sp"):
        abort(403)

    ctx = dashboard.cached(dashboard.sp_onboarding, get_db(), current_user, request.args)
    if ctx["per"]["error"]:
        flash(ctx["per"]["error"], "error")
    return render_template("main/dash_sp.html", d=ctx, dash="sp", page_title="Dashboard · SP Onboarding")


@bp.route("/dashboard/entity-tickets")
@role_required(VIEWER)
def dashboard_entities():
    from .. import dashboard

    if not dashboard_allowed(current_user, "entities"):
        abort(403)

    ctx = dashboard.cached(dashboard.entity_tickets, get_db(), current_user, request.args)
    if ctx["per"]["error"]:
        flash(ctx["per"]["error"], "error")
    return render_template("main/dash_entities.html", d=ctx, dash="entities",
                           page_title="Dashboard · Entity tickets")


@bp.route("/m/<slug>", methods=["GET", "POST"])
@role_required(VIEWER)
def menu(slug):
    menus = MenuRepository(get_db())
    item = _menu_or_404(slug)
    if item.get("parent_id") is None:
        level = menu_level(current_user, item["_id"])
        if level == NONE:
            abort(403)
        children = [c for c in menus.children(item["_id"]) if c.get("active", True)
                    and (level == EDIT or c.get("view") != VIEW_CREATE)]
        return render_template("main/parent.html", menu=item, children=children,
                               active_menu=item, page_title=item["name"])
    parent = menus.get(item["parent_id"])
    if parent is None or not parent.get("active", True):
        abort(404)
    if menu_level(current_user, parent["_id"]) == NONE:
        abort(403)
    screen = ScreenRepository(get_db()).get(item.get("screen_id")) if item.get("screen_id") else None
    if item["view"] == VIEW_CREATE and screen:
        return _create_view(item, parent, screen)
    if item["view"] == VIEW_LIST and screen:
        return _list_view(item, parent, screen)
    return render_template("main/placeholder.html", menu=item, parent=parent,
                           active_menu=item, page_title=item["name"])


def _create_view(item, parent, screen):
    if menu_level(current_user, parent["_id"]) < EDIT:
        abort(403)
    records = _records()
    values, errors = {}, {}
    if request.method == "POST":
        data, errors, uploads = records.validate(screen, request.form, request.files)
        if not errors:
            record = records.create(screen, data, uploads, current_user,
                                    acronym=MenuRepository(get_db()).acronym_for(parent),
                                    menu_id=item["_id"],
                                    owner=_picked_owner(current_user.username))
            changes = describe_changes(screen, {}, record["data"])
            changes.append({"key": "owner", "label": "Owner", "old": None,
                            "new": _user_name(record["owner"])})
            AuditRepository(get_db()).log(screen, record, current_user, "created", changes)
            _add_comment(screen, record, records)
            flash("%s %s saved." % (screen["record_label"], record["number"]), "success")
            return redirect(url_for("main.record", screen_slug=screen["slug"],
                                    record_id=str(record["_id"])))
        values = _redisplay(screen, data)
        flash("Fix the highlighted fields and save again.", "error")
    list_menu = MenuRepository(get_db()).for_screen(screen["_id"], VIEW_LIST)
    return render_template("main/form.html", screen=screen, menu=item, parent=parent,
                           active_menu=item, record=None, values=values, errors=errors,
                           next_no=records.preview_number(MenuRepository(get_db()).acronym_for(parent)),
                           list_menu=list_menu, owners=_owner_choices(),
                           owner=values.get("_owner") or current_user.username,
                           mode="create", page_title=item["name"])


def _show_cancelled() -> bool:
    return request.args.get("cancelled") == "1"


def _cancel_clause(screens, status_filtered=False):
    """Clause hiding cancelled records unless "Show cancelled" is on (or a status is picked)."""
    from ..indexing import hide_cancelled

    return None if (_show_cancelled() or status_filtered) else hide_cancelled(screens)


def _has_cancelled(screens) -> bool:
    from ..indexing import cancelled_values

    return any(cancelled_values(sc) for sc in screens)


def _list_view(item, parent, screen):
    shown = {f["key"] for f in ScreenRepository(get_db()).list_columns(screen)}
    # Every field can be added to the list; the admin's list columns are shown by default.
    columns = [f for f in ScreenRepository.fields(screen) if f["control"] != "auto_number"]
    colset = column_set("list:%s" % screen["_id"],
                        [(f["key"], f["label"], f["key"] in shown) for f in columns]
                        + [("_created", "Created", True)])
    filter_fields = _filter_fields(screen)
    filters = {f["key"]: request.args.get(f["key"], "") for f in filter_fields}
    q = request.args.get("q", "").strip()
    page, per_page = page_args()
    since, until, period = _time_frame(request.args.get("period", "all"))
    window = False
    if q and period == "all":  # text searches cover the last 6 months unless a frame is picked
        since, window = utcnow() - timedelta(days=TEXT_WINDOW_DAYS), True
    searching = bool(q or any(filters.values()))
    records = _records()
    from ..indexing import status_field

    sf = status_field(screen)
    exclude = _cancel_clause([screen], bool(sf and filters.get(sf["key"])))
    rows, total = records.search(screen, q, filters, page, since=since, until=until,
                                 page_size=per_page, cap=SEARCH_CAP if searching else None,
                                 exclude=exclude)
    window = window and records.mode == "text"
    hint_fields = [f["label"] for f in ScreenRepository.fields(screen)
                   if f.get("searchable") and f["control"] not in OPTION_CONTROLS + ("file", "user", "table")][:2]
    search_hint = "Search " + (" or ".join(hint_fields) if hint_fields else screen["record_label"].lower() + "s") + "…"
    create_menu = MenuRepository(get_db()).for_screen(screen["_id"], VIEW_CREATE)
    return render_template("main/list.html", screen=screen, menu=item, parent=parent,
                           active_menu=item, columns=columns, colset=colset,
                           col_on={c["key"]: c["on"] for c in colset}, rows=rows, total=total,
                           q=q, filters=filters, filter_fields=filter_fields, page=page,
                           period=period, periods=PERIODS, years=_year_options([screen["_id"]]),
                           search_hint=search_hint, window=window, id_match=records.mode == "id",
                           cap=SEARCH_CAP, capped=searching and total > SEARCH_CAP,
                           page_size=per_page, create_menu=create_menu, ranges=RANGES,
                           show_cancelled=_show_cancelled(), has_cancelled=_has_cancelled([screen]),
                           mail_people=_mail_people(), mail_on=_mail_on(),
                           can_edit=menu_level(current_user, parent["_id"]) >= EDIT,
                           pdf_tabs=ScreenRepository.tabs(screen), page_title=item["name"])


# ---------------- Column chooser ----------------

def _col_key(table: str) -> str:
    return "tables." + table.replace(".", "_").replace("$", "_")


def column_set(table: str, columns):
    """[{key, label, on}] for a list table: columns are (key, label, shown_by_default).
    The Super Admin's choice (settings "list_columns", the same for every user) wins over the default."""
    doc = get_db().settings.find_one({"_id": "list_columns"}) or {}
    saved = (doc.get("tables") or {}).get(table.replace(".", "_").replace("$", "_"))
    keys = {k for k, _, _ in columns}
    if saved is not None and not keys.intersection(saved):
        saved = None  # every saved column is gone: back to the default
    return [{"key": k, "label": label, "on": (k in saved) if saved is not None else bool(default)}
            for k, label, default in columns]


@bp.route("/prefs/columns", methods=["POST"])
@role_required(SUPER_ADMIN)
def save_columns():
    """Save the columns shown in one list table for every user (JSON {table, columns} or {table, reset})."""
    body = request.get_json(silent=True) or {}
    table = str(body.get("table") or "")[:80]
    if not table:
        abort(400)
    cols = None if body.get("reset") else body.get("columns")
    if cols is not None and not isinstance(cols, list):
        abort(400)
    if cols is None:
        get_db().settings.update_one({"_id": "list_columns"}, {"$unset": {_col_key(table): ""}})
    else:
        get_db().settings.update_one(
            {"_id": "list_columns"},
            {"$set": {_col_key(table): [str(c)[:80] for c in cols][:200],
                      "updated_at": utcnow(), "updated_by": current_user.username}}, upsert=True)
    return jsonify(ok=True)


def _filter_fields(screen):
    """Searchable dropdown-like fields shown as list filters; user fields list the users."""
    from ..records import user_choices

    out = []
    for f in ScreenRepository.fields(screen):
        if not f.get("searchable"):
            continue
        if f["control"] in OPTION_CONTROLS:
            out.append(f)
        elif f["control"] == "user":
            out.append(dict(f, options=[{"value": u, "label": n, "active": True}
                                        for u, n in user_choices(editors_only=False)]))
    return out


def _list_filters(screen):
    filter_fields = _filter_fields(screen)
    return {f["key"]: request.args.get(f["key"], "") for f in filter_fields}


@bp.route("/m/<slug>/export.xlsx")
@role_required(VIEWER)
def export_list(slug):
    """Excel export of a list view: current search and filters, for the chosen time frame."""
    item = _menu_or_404(slug)
    screen = ScreenRepository(get_db()).get(item.get("screen_id")) if item.get("screen_id") else None
    if item.get("parent_id") is None or item.get("view") != VIEW_LIST or screen is None:
        abort(404)
    if menu_level(current_user, item["parent_id"]) == NONE:
        abort(403)
    try:
        since, until, label = parse_range(request.args)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.menu", slug=slug))
    parent = MenuRepository(get_db()).get(item["parent_id"])
    params = {"screen_id": screen["_id"], "q": request.args.get("q", ""),
              "filters": _list_filters(screen), "since": since, "until": until, "label": label,
              "show_cancelled": _show_cancelled()}
    return _export("list", params, "%s · %s" % (item["name"], label),
                   parent["name"] if parent else screen["name"], screen["slug"].replace("-", "_"))


def _add_comment(screen, doc, records) -> bool:
    """Save the comment text/file sent with a form, log it and notify. True when one was added."""
    comment = records.add_comment(screen, doc, request.form.get("comment_text", ""),
                                  request.files.get("comment_file"), current_user)
    if comment is None:
        return False
    note = comment["text"] or "(file only)"
    if comment.get("file"):
        note += " [%s]" % comment["file"]["stored_name"]
    AuditRepository(get_db()).log(screen, doc, current_user, "commented",
                                  [{"key": "comment", "label": "Comment", "old": None,
                                    "new": note[:300]}])
    return True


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
    level = record_level(current_user, get_db(), doc)
    if level == NONE:
        abort(403)
    values, errors = {}, {}
    if request.method == "GET":
        AuditRepository(get_db()).mark_record_read(current_user.doc["_id"], doc["_id"])
    if request.method == "POST":
        if level < EDIT:
            abort(403)
        data, errors, uploads = records.validate(screen, request.form, request.files, doc)
        if not errors:
            before = dict(doc.get("data", {}))
            old_owner = records.owner_of(doc)
            records.update(screen, doc, data, uploads, current_user)
            changes = describe_changes(screen, before, doc["data"])
            if records.set_owner(doc, _picked_owner(old_owner), current_user):
                changes.append({"key": "owner", "label": "Owner", "old": _user_name(old_owner),
                                "new": _user_name(doc["owner"])})
            if changes:
                AuditRepository(get_db()).log(screen, doc, current_user, "updated", changes)
            flash("%s %s updated." % (screen["record_label"], doc["number"]), "success")
            return redirect(url_for("main.record", screen_slug=screen_slug, record_id=record_id))
        values = _redisplay(screen, data)
        flash("Fix the highlighted fields and save again.", "error")
    return render_template("main/form.html", screen=screen, menu=list_menu, parent=parent,
                           active_menu=list_menu, record=doc, values=values, errors=errors,
                           next_no=None, list_menu=list_menu, owners=_owner_choices(),
                           owner=values.get("_owner") or records.owner_of(doc),
                           record_files=bool(records.files(screen, doc)),
                           pdf_tabs=ScreenRepository.tabs(screen),
                           activity=AuditRepository(get_db()).for_record(doc["_id"])[:20],
                           can_edit=level >= EDIT,
                           mode="edit" if level >= EDIT and request.args.get("mode") != "view" else "view",
                           page_title="%s %s" % (screen["record_label"], doc["number"]))


def _record_or_404(screen_slug, record_id, need=VIEW):
    screen = ScreenRepository(get_db()).by_slug(screen_slug)
    doc = _records().get(screen, record_id) if screen else None
    if doc is None:
        abort(404)
    if record_level(current_user, get_db(), doc) < need:
        abort(403)
    return screen, doc


def _mail_people():
    """[(username, name, email)] of active users with an email address, for the Email pop-up."""
    rows = get_db().users.find({"active": True, "email": {"$nin": [None, ""]}},
                               {"username": 1, "display_name": 1, "email": 1})
    return sorted(((u["username"], u.get("display_name") or u["username"], u["email"]) for u in rows),
                  key=lambda x: x[1].lower())


def _mail_on() -> bool:
    from .. import mailer

    return mailer.enabled(current_app.config["PULSE"])


def _safe_next(default):
    nxt = request.form.get("next") or ""
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else default


@bp.route("/s/<screen_slug>/r/<record_id>/email", methods=["POST"])
@role_required(VIEWER)
def email_record(screen_slug, record_id):
    """Email the ticket's current details to the chosen users (sharing only, no update)."""
    from .. import mailer
    from ..audit import record_title

    screen, doc = _record_or_404(screen_slug, record_id)
    menus = MenuRepository(get_db())
    list_menu = menus.for_screen(screen["_id"], VIEW_LIST)
    back = _safe_next(url_for("main.menu", slug=list_menu["slug"]) if list_menu else url_for("main.home"))
    people = {u: (n, e) for u, n, e in _mail_people()}
    picked = [u for u in dict.fromkeys(request.form.getlist("to")) if u in people][:mailer.MAX_RECIPIENTS]
    if not picked:
        flash("Choose at least one person to email.", "error")
        return redirect(back)
    to = [people[u][1] for u in picked]
    cc = [current_user.email] if request.form.get("cc_me") and current_user.email and current_user.email not in to else []
    parent = menus.get(list_menu["parent_id"]) if list_menu else None
    cfg = current_app.config["PULSE"]
    base = (cfg.get("mail", {}).get("base_url") or request.url_root).rstrip("/")
    link = base + url_for("main.record", screen_slug=screen["slug"], record_id=str(doc["_id"]), mode="view")
    msg = mailer.build(screen, doc, title=record_title(screen, doc), track=parent["name"] if parent else screen["name"],
                       track_emoji=(parent or {}).get("emoji") or "", sender=current_user.display_name,
                       note=request.form.get("note", ""), link=link, app_name=cfg["app"]["name"])
    try:
        mailer.send(cfg, to, cc, msg["subject"], msg["html"], msg["text"], reply_to=current_user.email)
    except mailer.MailError as exc:
        current_app.logger.warning("Email of %s failed: %s", doc.get("number"), exc)
        flash(str(exc), "error")
        return redirect(back)
    names = ", ".join(people[u][0] for u in picked)
    AuditRepository(get_db()).log(screen, doc, current_user, "emailed",
                                  [{"key": "email", "label": "Emailed to", "old": None, "new": names[:300]}],
                                  notify=False)
    flash("%s emailed to %s." % (doc["number"], names), "success")
    return redirect(back)


@bp.route("/s/<screen_slug>/r/<record_id>/file/<key>")
@role_required(VIEWER)
def download(screen_slug, record_id, key):
    screen, doc = _record_or_404(screen_slug, record_id)
    records = _records()
    match = [(f, m) for f, m in records.files(screen, doc) if f["key"] == key]
    i = request.args.get("i", 0, type=int) or 0
    if not 0 <= i < len(match):
        abort(404)
    meta = match[i][1]
    path = records.file_path(meta)
    if path is None:
        abort(404)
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
    options = {}
    if request.args.get("pick"):  # sent by the "choose tabs" pop-up
        options = {"tabs": set(request.args.getlist("tab")),
                   "comments": bool(request.args.get("comments")),
                   "audit": bool(request.args.get("audit"))}
        if not options["tabs"] and not options["comments"] and not options["audit"]:
            flash("Pick at least one section for the PDF.", "error")
            return redirect(request.referrer or url_for("main.record", screen_slug=screen_slug,
                                                        record_id=record_id))
    pdf = build_record_pdf(screen, doc, current_app.config["PULSE"]["app"]["name"],
                           current_user.display_name, **options)
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name="%s_Report.pdf" % doc["number"])


# Records are never deleted from the portal: set their Status to Cancelled instead. Lists hide
# cancelled records unless "Show cancelled" is ticked.


@bp.route("/s/<screen_slug>/r/<record_id>/comment", methods=["POST"])
@role_required(VIEWER)
def add_comment(screen_slug, record_id):
    screen, doc = _record_or_404(screen_slug, record_id, need=EDIT)
    if _add_comment(screen, doc, _records()):
        flash("Comment added to %s." % doc["number"], "success")
    else:
        flash("Write a comment or attach a file first.", "error")
    return redirect(url_for("main.record", screen_slug=screen_slug, record_id=record_id,
                            mode=request.form.get("mode") or None, _anchor="comments"))


@bp.route("/s/<screen_slug>/r/<record_id>/comment/<comment_id>/file")
@role_required(VIEWER)
def comment_file(screen_slug, record_id, comment_id):
    _, doc = _record_or_404(screen_slug, record_id)
    records = _records()
    comment = records.comment(doc, comment_id)
    meta = (comment or {}).get("file")
    path = records.file_path(meta) if meta else None
    if path is None:
        abort(404)
    return send_file(path, as_attachment=True, download_name=meta["stored_name"],
                     mimetype=meta.get("content_type") or None)


# ---------------- Notifications ----------------

@bp.route("/notifications")
@role_required(VIEWER)
def notifications():
    groups = AuditRepository(get_db()).recent_groups(current_user.doc["_id"], limit=1000)
    page, per_page = page_args()
    return render_template("main/notifications.html", groups=paginate(groups, page, per_page),
                           total=len(groups), page=page, page_size=per_page,
                           page_title="Notifications")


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
    upload = get_db().bulk_uploads.find_one({"_id": rid}, {"ref": 1})
    if upload:
        from ..perms import can_bulk_upload

        if can_bulk_upload(current_user):
            return redirect(url_for("tools.upload", upload_id=record_id))
        return redirect(url_for("main.audit_trail", q=upload.get("ref", "")))
    if get_db().bulk_updates.find_one({"_id": rid}, {"_id": 1}):
        return redirect(url_for("tools.bulk_update_run", run_id=record_id))
    rec = get_db().records.find_one({"_id": rid})
    screen = ScreenRepository(get_db()).get(rec["screen_id"]) if rec else None
    if rec is None or screen is None or rec.get("deleted"):
        flash("That record has been deleted. Its history is in the Audit Trail.", "info")
        return redirect(url_for("main.audit_trail", q=(rec or {}).get("number", "")))
    return redirect(url_for("main.record", screen_slug=screen["slug"], record_id=record_id,
                            mode="view"))


@bp.route("/notifications/live")
@role_required(VIEWER)
def live_notifications():
    """Unread count and the bell panel's HTML, polled by the page so new activity shows at once."""
    audit = AuditRepository(get_db())
    uid = current_user.doc["_id"]
    count = audit.unread_count(uid)
    nxt = request.args.get("next", "")
    html = current_app.jinja_env.get_template("partials/notif_panel.html").render(
        notice_count=count, notice_groups=audit.recent_groups(uid, limit=25), request=request,
        next_path=nxt if nxt.startswith("/") and not nxt.startswith("//") else "")
    resp = jsonify(count=count, html=html)
    resp.headers["Cache-Control"] = "no-store"
    return resp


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

    from ..audit import ACTION_LABELS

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
    page, per_page = page_args()
    searching = bool(q.strip() or username or action or date_from or date_to)
    window = bool(q.strip()) and not (date_from or date_to)
    repo = AuditRepository(get_db())
    rows, total = repo.search(date_from, date_to, q, username, action, page, page_size=per_page,
                              exclude_screens=_hidden_screen_ids(),
                              since=utcnow() - timedelta(days=TEXT_WINDOW_DAYS) if window else None,
                              cap=SEARCH_CAP if searching else None)
    users = sorted(u["username"] for u in get_db().users.find({}, {"username": 1}))
    colset = column_set("audit", [("user", "User", True), ("record", "Record", True),
                                  ("action", "Action", True), ("details", "Details", True)])
    return render_template("main/audit.html", colset=colset, rows=rows, total=total, page=page,
                           page_size=per_page, ranges=RANGES, q=q, user=username, action=action,
                           date_from=request.args.get("from", ""),
                           date_to=request.args.get("to", ""), users=users,
                           action_labels=ACTION_LABELS, page_title="Audit Trail", cap=SEARCH_CAP,
                           capped=searching and total > SEARCH_CAP, window=window)


@bp.route("/audit/export.xlsx")
@role_required(VIEWER)
def export_audit():
    try:
        since, until, label = parse_range(request.args)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.audit_trail"))
    params = {"q": request.args.get("q", ""), "user": request.args.get("user", ""),
              "action": request.args.get("action", ""), "since": since, "until": until, "label": label}
    return _export("audit", params, "Audit trail · %s" % label, "Audit trail", "audit_trail")


# ---------------- Excel exports (direct or background) ----------------

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _export(kind, params, name, ticket_type, file_base):
    """Up to 100 days: download now. Longer (max 1 year): queue for the export worker."""
    from .. import jobs

    if jobs.needs_background(params.get("since"), params.get("until")):
        jobs.queue(get_db(), current_user, kind, params, name, ticket_type)
        if not jobs.worker_alive(get_db()) and not current_app.config.get("TESTING"):
            jobs.run_in_background(current_app._get_current_object())
        flash("Your export is being prepared. You'll find it under My exports when it's ready "
              "(you can keep working meanwhile).", "success")
        return redirect(url_for("main.my_exports"))
    data, _ = jobs.build(get_db(), kind, params, current_user.doc,
                         current_app.config["PULSE"]["app"]["name"])
    stamp = timefmt.now_local().strftime("%Y%m%d_%H%M")
    return send_file(io.BytesIO(data), as_attachment=True, mimetype=XLSX,
                     download_name="%s_%s.xlsx" % (file_base, stamp))


@bp.route("/exports")
@role_required(VIEWER)
def my_exports():
    from .. import jobs

    rows = jobs.for_user(get_db(), current_user.doc["_id"])
    get_db().exports.update_many({"user_id": current_user.doc["_id"], "status": "ready", "seen": False},
                                 {"$set": {"seen": True}})
    pending = any(j["status"] in ("queued", "running") for j in rows)
    if pending and not jobs.worker_alive(get_db()) and not current_app.config.get("TESTING"):
        jobs.run_in_background(current_app._get_current_object())  # picks up anything left queued
    return render_template("main/exports.html", rows=rows, pending=pending,
                           retention=jobs.RETENTION_DAYS, page_title="My exports")


@bp.route("/exports/<export_id>/download")
@role_required(VIEWER)
def download_export(export_id):
    from .. import jobs

    job = jobs.get(get_db(), current_user.doc["_id"], export_id) or abort(404)
    path = os.path.join(jobs.export_dir(current_app), job.get("file") or "")
    if job["status"] != "ready" or not os.path.isfile(path):
        abort(404)
    return send_file(path, as_attachment=True, mimetype=XLSX, download_name=jobs.file_name(job))


@bp.route("/exports/<export_id>/delete", methods=["POST"])
@role_required(VIEWER)
def delete_export(export_id):
    from .. import jobs

    job = jobs.get(get_db(), current_user.doc["_id"], export_id) or abort(404)
    jobs.delete(get_db(), jobs.export_dir(current_app), job)
    flash("Export deleted.", "success")
    return redirect(url_for("main.my_exports"))


# ---------------- Global search ----------------

def _matched_in(screen, rec, q):
    """Label of the first field that matches q, for the results list."""
    ql = q.lower()
    if ql in (rec.get("number") or "").lower():
        return "Number"
    data = rec.get("data", {})
    for f in ScreenRepository.fields(screen or {"fields": []}, include_archived=True):
        value = data.get(f["key"])
        if f["control"] == "file":
            value = value.get("stored_name") if isinstance(value, dict) else ""
        from ..records import display_value
        shown = display_value(f, value) if f["control"] != "file" else value
        if shown and ql in str(shown).lower():
            return f["label"]
    if ql in (rec.get("owner") or "").lower():
        return "Owner"
    if ql in (rec.get("created_by") or "").lower():
        return "Created by"
    if any(ql in (c.get("text") or "").lower() for c in rec.get("comments") or []):
        return "Comment"
    return ""


@bp.route("/search")
@role_required(VIEWER)
def global_search():
    from ..audit import record_title

    q = (request.args.get("q") or "").strip()
    screens = _visible_screens()
    by_id = {sc["_id"]: sc for sc in screens}
    page, per_page = page_args()
    repo = _records()
    rows, total = repo.global_search(screens, q, page, per_page,
                                     since=utcnow() - timedelta(days=TEXT_WINDOW_DAYS), cap=SEARCH_CAP,
                                     exclude=_cancel_clause(screens))
    if total == 1 and page == 1 and rows[0].get("number", "").lower() == q.lower():
        sc = by_id.get(rows[0]["screen_id"])
        if sc:  # exact record number: open it straight away
            return redirect(url_for("main.record", screen_slug=sc["slug"],
                                    record_id=str(rows[0]["_id"]), mode="view"))
    results = []
    for r in rows:
        sc = by_id.get(r["screen_id"])
        if sc is None:
            continue
        results.append({"rec": r, "screen": sc, "title": record_title(sc, r),
                        "status": _status_of(sc, r), "matched": _matched_in(sc, r, q),
                        "owner": _user_name(_records().owner_of(r))})
    colset = column_set("search", [("type", "Type", True), ("title", "Title", True),
                                   ("status", "Status", True), ("owner", "Owner", True),
                                   ("matched", "Matched in", True), ("created", "Created", True)])
    return render_template("main/search.html", colset=colset, q=q, results=results, total=total, page=page,
                           page_size=per_page, page_title="Search", id_match=repo.mode == "id",
                           window=repo.mode == "text", cap=SEARCH_CAP, capped=total > SEARCH_CAP,
                           ledgers=_ledger_links(q) if q and not total else [],
                           show_cancelled=_show_cancelled(), has_cancelled=_has_cancelled(screens))


# ---------------- My records ----------------

def _status_field(screen):
    return next((f for f in ScreenRepository.fields(screen)
                 if f["control"] in OPTION_CONTROLS
                 and (f["key"] == "status" or f["label"].strip().lower() == "status")), None)


def _status_of(screen, rec):
    """(label, chip class) of the record's status, or None."""
    from ..records import chip_class, display_value

    f = _status_field(screen)
    if not f:
        return None
    raw = rec.get("data", {}).get(f["key"])
    shown = display_value(f, raw)
    return (shown, chip_class(f, raw)) if shown else None


def _my_query(screens):
    """Parse the My records filters: (screen or None, status alternatives, since, until)."""
    from datetime import datetime, timedelta

    from ..timefmt import local_day_start_utc

    since = until = None
    for name in ("cfrom", "cto"):
        raw = request.args.get(name, "")
        if not raw:
            continue
        try:
            day = datetime.strptime(raw, "%Y-%m-%d")
        except ValueError:
            flash("Dates must look like 2026-12-31.", "error")
            continue
        if name == "cfrom":
            since = local_day_start_utc(day)
        else:
            until = local_day_start_utc(day + timedelta(days=1))
    screen = next((sc for sc in screens if str(sc["_id"]) == request.args.get("type")), None)
    status = request.args.get("status", "")
    statuses = []
    if status:
        for sc in ([screen] if screen else screens):
            f = _status_field(sc)
            if f and any(o["value"] == status for o in f["options"]):
                statuses.append({"screen_id": sc["_id"], "data.%s" % f["key"]: status})
        if not statuses:
            statuses = [{"_id": None}]  # status not used anywhere: no matches
    return screen, statuses, since, until


def _status_options(screens):
    seen, out = set(), []
    for sc in screens:
        f = _status_field(sc)
        for o in (f or {}).get("options", []):
            if o["value"] not in seen:
                seen.add(o["value"])
                out.append(o)
    return out


@bp.route("/my")
@role_required(VIEWER)
def my_records():
    screens = _visible_screens()
    by_id = {sc["_id"]: sc for sc in screens}
    screen, statuses, since, until = _my_query(screens)
    page, per_page = page_args()
    searching = bool(screen or statuses or since or until)
    rows, total = _records().owned(current_user.username, since, until, statuses,
                                   screen["_id"] if screen else None, page, per_page,
                                   screen_ids=[sc["_id"] for sc in screens],
                                   cap=SEARCH_CAP if searching else None,
                                   exclude=_cancel_clause(screens, bool(statuses)))
    from ..audit import record_title

    results = [{"rec": r, "screen": by_id[r["screen_id"]], "title": record_title(by_id[r["screen_id"]], r),
                "status": _status_of(by_id[r["screen_id"]], r)} for r in rows if r["screen_id"] in by_id]
    colset = column_set("my", [("type", "Type", True), ("title", "Title", True),
                               ("status", "Status", True), ("created", "Created", True),
                               ("updated", "Last updated", True)])
    return render_template("main/my_records.html", colset=colset, results=results, total=total, page=page,
                           page_size=per_page, screens=screens, status_options=_status_options(screens),
                           f_type=request.args.get("type", ""), f_status=request.args.get("status", ""),
                           f_from=request.args.get("cfrom", ""), f_to=request.args.get("cto", ""),
                           ranges=RANGES, page_title="My records", cap=SEARCH_CAP,
                           show_cancelled=_show_cancelled(), has_cancelled=_has_cancelled(screens),
                           capped=searching and total > SEARCH_CAP)


@bp.route("/my/export.xlsx")
@role_required(VIEWER)
def export_my_records():
    screens = _visible_screens()
    screen, statuses, since, until = _my_query(screens)
    try:
        r_since, r_until, label = parse_range(request.args)
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("main.my_records"))
    if r_since or r_until:
        since, until = r_since or since, r_until or until
    params = {"since": since, "until": until, "statuses": statuses,
              "screen_id": screen["_id"] if screen else None, "label": label,
              "show_cancelled": _show_cancelled() or bool(statuses)}
    return _export("my", params, "My records · %s" % label, "My records", "my_records")


@bp.route("/healthz")
def healthz():
    ok = ping()
    return jsonify(status="ok" if ok else "degraded", mongo=ok), (200 if ok else 503)


# ---------------- Reports (user menu) ----------------

@bp.route("/reports")
@role_required(VIEWER)
def reports():
    """Every generated report in one list: scheduled, report builder and ticket reports."""
    from .. import reports_hub as hub

    db = get_db()
    allowed = hub.sources_for(current_user, db)
    if not allowed:
        abort(403)
    a = request.args
    d_from, d_to, since, until, err = hub.date_range(a.get("from", ""), a.get("to", ""))
    if err:
        flash(err, "info")
    f = {"q": a.get("q", "").strip()[:120], "source": a.get("source", "") if a.get("source") in allowed else "",
         "parent_id": a.get("parent_id", ""), "state": a.get("state", "") if a.get("state") in ("draft", "complete") else "",
         "from": d_from.isoformat(), "to": d_to.isoformat()}
    data = hub.collect(db, current_user, f["q"], f["source"], f["parent_id"], f["state"], since, until)
    page = max(1, int(a.get("page", "1") or 1)) if (a.get("page", "1") or "1").isdigit() else 1
    rows = data["rows"]
    pages = max(1, (len(rows) + hub.PAGE - 1) // hub.PAGE)
    page = min(page, pages)
    return render_template("main/reports.html", rows=rows[(page - 1) * hub.PAGE: page * hub.PAGE], n=len(rows),
                           page=page, pages=pages, counts=data["counts"], total=data["total"], f=f,
                           sources=[(k, l) for k, l in hub.SOURCES if k in allowed],
                           types=hub.ticket_types(db) if "ticket" in allowed or "builder" in allowed else [],
                           states=hub.STATES, page_title="Reports")


def _reports_allowed():
    """Scheduled report pages: feature "reports"."""
    from ..features import allowed

    if not allowed(current_user, get_db(), "reports"):
        abort(403)


@bp.route("/reports/<run_id>")
@role_required(VIEWER)
def report_view(run_id):
    from ..util import oid

    _reports_allowed()
    run = get_db().report_runs.find_one({"_id": oid(run_id)}, {"html": 0}) or abort(404)
    return render_template("main/report_view.html", run=run, page_title=run["subject"])


@bp.route("/reports/<run_id>/html")
@role_required(VIEWER)
def report_html(run_id):
    from ..util import oid

    _reports_allowed()
    run = get_db().report_runs.find_one({"_id": oid(run_id)}, {"html": 1}) or abort(404)
    return run["html"]
