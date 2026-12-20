from flask import abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from .. import features, mailer
from ..db import get_db
from ..menus import EMOJI_CHOICES, VIEW_LABELS, VIEW_LIST, MenuError, MenuRepository
from ..rbac import SUPER_ADMIN, role_required
from ..records import RecordRepository
from ..screens import (COLUMN_TYPES, CONTROLS, DATA_TYPES, OPTION_COLORS, WIDTHS, SchemaError,
                       ScreenRepository, clean_columns, clean_options, FIELD_ROLES, STATUS_GROUPS,
                       CALC_OPS, CALC_UNITS, calc_operands, merge_bulk)
from . import bp


def _menus():
    return MenuRepository(get_db())


def _screens():
    return ScreenRepository(get_db())


def _screen_or_404(screen_id):
    screen = _screens().get(screen_id)
    if screen is None:
        abort(404)
    return screen


def _direction():
    return 1 if request.form.get("direction") == "down" else -1


@bp.route("/")
@role_required(SUPER_ADMIN)
def index():
    db = get_db()
    stats = {"menus": db.menus.count_documents({}), "screens": db.screens.count_documents({}),
             "users": db.users.count_documents({})}
    del stats
    return redirect(url_for("admin.users"))


# ---------------- Menus ----------------

@bp.route("/menus")
@role_required(SUPER_ADMIN)
def menus():
    return render_template("admin/menus.html", tree=_menus().tree(include_inactive=True),
                           screens={s["_id"]: s for s in _screens().all()},
                           view_labels=VIEW_LABELS, admin_section="menus", page_title="Menus")


@bp.route("/menus/new", methods=["GET", "POST"])
@bp.route("/menus/<menu_id>/edit", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def menu_form(menu_id=None):
    repo = _menus()
    menu = repo.get(menu_id) if menu_id else None
    if menu_id and menu is None:
        abort(404)
    parent_id = request.values.get("parent_id") or (str(menu["parent_id"]) if menu and menu.get("parent_id") else None)
    is_child = bool(parent_id)
    form = request.form
    view, screen_id = _parse_target(form.get("target"), form)
    if request.method == "POST":
        try:
            if menu:
                repo.update(menu, form.get("name"), form.get("emoji"), form.get("description"),
                            active=form.get("active") == "1", view=view,
                            screen_id=screen_id, user=current_user.username,
                            acronym=form.get("acronym"))
                if menu.get("parent_id") is None and "ledger_id" in form:
                    repo.set_ledger(menu, form.get("ledger_id"), current_user.username)
                flash("Menu updated.", "success")
            else:
                repo.create(form.get("name"), form.get("emoji"), form.get("description"),
                            parent_id=parent_id, view=view,
                            screen_id=screen_id, user=current_user.username,
                            acronym=form.get("acronym"))
                flash("Menu created.", "success")
            return redirect(url_for("admin.menus"))
        except MenuError as exc:
            flash(str(exc), "error")
    values = dict(form.to_dict(), view=view, screen_id=screen_id) if request.method == "POST" \
        else (menu or {})
    parent = repo.get(parent_id) if parent_id else None
    ledgers, ledger = [], None
    if menu and not is_child:
        ledgers = [c for c in repo.children(menu["_id"]) if c.get("view") == "list"]
        ledger = repo.ledger_for(menu)
    return render_template("admin/menu_form.html", menu=menu, values=values, parent=parent,
                           ledgers=ledgers, ledger=ledger,
                           is_child=is_child, emojis=EMOJI_CHOICES, view_labels=VIEW_LABELS,
                           screens=_screens().all(), admin_section="menus",
                           page_title=("Edit" if menu else "New") + (" sub menu" if is_child else " menu"))


def _parse_target(target, form):
    """The sub menu form sends one 'target' such as 'create:<screen_id>'."""
    if target:
        view, _, screen_id = target.partition(":")
        return view, (screen_id or None)
    return form.get("view") or "placeholder", form.get("screen_id") or None


@bp.route("/menus/<menu_id>/move", methods=["POST"])
@role_required(SUPER_ADMIN)
def menu_move(menu_id):
    menu = _menus().get(menu_id) or abort(404)
    _menus().move(menu, _direction())
    return redirect(url_for("admin.menus"))


@bp.route("/menus/<menu_id>/delete", methods=["POST"])
@role_required(SUPER_ADMIN)
def menu_delete(menu_id):
    menu = _menus().get(menu_id) or abort(404)
    try:
        _menus().delete(menu)
        flash("Deleted %s." % menu["name"], "success")
    except MenuError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.menus"))


# ---------------- Screens ----------------

@bp.route("/screens", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def screens():
    if request.method == "POST":
        try:
            screen = _screens().create(request.form.get("name"), request.form.get("record_label"),
                                       request.form.get("description"), user=current_user.username)
            flash("Screen created. Add tabs and fields below.", "success")
            return redirect(url_for("admin.builder", screen_id=str(screen["_id"])))
        except SchemaError as exc:
            flash(str(exc), "error")
    db = get_db()
    all_screens = _screens().all()
    counts = {s["_id"]: db.records.count_documents({"screen_id": s["_id"], "deleted": {"$ne": True}})
              for s in all_screens}
    # Where each screen is used: "parent › sub menu" for every sub menu pointing at it.
    parents = {m["_id"]: m for m in db.menus.find({"parent_id": None})}
    locations = {s["_id"]: [] for s in all_screens}
    for m in db.menus.find({"screen_id": {"$ne": None}, "parent_id": {"$ne": None}}).sort("order", 1):
        parent = parents.get(m["parent_id"])
        if m["screen_id"] in locations and parent:
            locations[m["screen_id"]].append({"parent": parent, "menu": m})
    return render_template("admin/screens.html", screens=all_screens, counts=counts,
                           locations=locations, admin_section="screens", page_title="Screens")


@bp.route("/screens/<screen_id>")
@role_required(SUPER_ADMIN)
def builder(screen_id):
    screen = _screen_or_404(screen_id)
    tabs = ScreenRepository.tabs(screen)
    tab_id = request.args.get("tab") or tabs[0]["id"]
    tab = ScreenRepository.tab(screen, tab_id) or tabs[0]
    return render_template(
        "admin/builder.html", screen=screen, tabs=tabs, tab=tab,
        fields=ScreenRepository.fields(screen, tab["id"]),
        archived=[f for f in ScreenRepository.fields(screen, include_archived=True)
                  if not f.get("active", True)],
        controls=CONTROLS, widths=WIDTHS, admin_section="screens",
        page_title=screen["name"])


@bp.route("/screens/<screen_id>/email", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def email_template(screen_id):
    """Pick the fields listed when a ticket of this screen is emailed, and the subject line."""
    screen = _screen_or_404(screen_id)
    if request.method == "POST":
        _screens().set_email_template(screen, request.form.getlist("in_email"), request.form.get("subject", ""),
                                      user=current_user.username)
        flash("Email template saved.", "success")
        return redirect(url_for("admin.email_template", screen_id=screen_id))
    from .. import mailer
    from ..audit import record_title

    sample = get_db().records.find_one({"screen_id": screen["_id"], "deleted": {"$ne": True}},
                                       sort=[("created_at", -1)])
    menus = MenuRepository(get_db())
    item = menus.for_screen(screen["_id"], "list") or menus.for_screen(screen["_id"], "create")
    parent = menus.get(item["parent_id"]) if item else None
    placeholders = mailer.subject_placeholders(screen)
    if sample:
        samples = mailer.subject_values(screen, sample, record_title(screen, sample),
                                        parent["name"] if parent else screen["name"])
    else:
        samples = {k: "[%s]" % label for k, label in placeholders}
    return render_template("admin/email_template.html", screen=screen, fields=ScreenRepository.fields(screen),
                           tabs={t["id"]: t["name"] for t in ScreenRepository.tabs(screen)},
                           placeholders=placeholders, samples=samples, sample_number=(sample or {}).get("number"),
                           subject=ScreenRepository.email_settings(screen)["subject"],
                           admin_section="screens", page_title="Email template · %s" % screen["name"])


@bp.route("/screens/<screen_id>/email/preview")
@role_required(SUPER_ADMIN)
def email_preview(screen_id):
    """The email as recipients see it, built from the newest ticket of the screen."""
    from flask import current_app

    from .. import mailer

    screen = _screen_or_404(screen_id)
    sample = get_db().records.find_one({"screen_id": screen["_id"], "deleted": {"$ne": True}},
                                       sort=[("created_at", -1)]) or {"number": "MM-YY-ACR-001", "data": {}}
    menus = MenuRepository(get_db())
    item = menus.for_screen(screen["_id"], "list") or menus.for_screen(screen["_id"], "create")
    parent = menus.get(item["parent_id"]) if item else None
    from ..audit import record_title

    msg = mailer.build(screen, sample, title=record_title(screen, sample), track=parent["name"] if parent else screen["name"],
                       track_emoji=(parent or {}).get("emoji") or "", sender=current_user.display_name,
                       note="", link="#", app_name=current_app.config["PULSE"]["app"]["name"])
    return msg["html"].replace("cid:" + mailer.LOGO_CID, url_for("static", filename="img/pulse-mark.png"))


@bp.route("/screens/<screen_id>/meta", methods=["POST"])
@role_required(SUPER_ADMIN)
def screen_meta(screen_id):
    screen = _screen_or_404(screen_id)
    try:
        _screens().update_meta(screen, request.form.get("name"), request.form.get("record_label"),
                               request.form.get("description"), user=current_user.username)
        flash("Screen details saved.", "success")
    except SchemaError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.builder", screen_id=screen_id, tab=request.form.get("tab")))


@bp.route("/screens/<screen_id>/tabs", methods=["POST"])
@role_required(SUPER_ADMIN)
def tab_action(screen_id):
    screen = _screen_or_404(screen_id)
    repo, action, tab_id = _screens(), request.form.get("action"), request.form.get("tab_id")
    user = current_user.username
    try:
        if action == "add":
            tab_id = repo.add_tab(screen, request.form.get("name"), user)["id"]
        elif action == "rename":
            repo.rename_tab(screen, tab_id, request.form.get("name"), user)
        elif action == "move":
            repo.move_tab(screen, tab_id, _direction(), user)
        elif action == "delete":
            repo.delete_tab(screen, tab_id, user)
            tab_id = None
        else:
            abort(400)
    except SchemaError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.builder", screen_id=screen_id, tab=tab_id))


@bp.route("/screens/<screen_id>/fields/new", methods=["GET", "POST"])
@bp.route("/screens/<screen_id>/fields/<field_id>", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def field_form(screen_id, field_id=None):
    screen = _screen_or_404(screen_id)
    field = ScreenRepository.field(screen, field_id) if field_id else None
    if field_id and field is None:
        abort(404)
    if request.method == "POST":
        values = request.form.to_dict()
        values["options"] = clean_options(*merge_bulk(request.form.getlist("option_label"),
                                                      request.form.getlist("option_value"),
                                                      request.form.getlist("option_active"),
                                                      request.form.getlist("option_color"),
                                                      request.form.get("option_bulk", "")),
                                            groups=request.form.getlist("option_group"))
        try:
            values["columns"] = clean_columns(request.form.getlist("col_label"),
                                              request.form.getlist("col_key"),
                                              request.form.getlist("col_type"),
                                              request.form.getlist("col_options"),
                                              request.form.getlist("col_required"),
                                              request.form.getlist("col_upcoming"))
            saved = _screens().save_field(screen, values, field_id, user=current_user.username)
            from ..indexing import status_field, sync_status_groups

            fresh = _screens().get(screen["_id"])
            sf = status_field(fresh)
            if sf and sf["key"] == saved["key"]:
                sync_status_groups(get_db(), fresh)  # option labels decide open / closed
            if saved.get("unique"):
                from ..records import RecordRepository

                RecordRepository.index_unique(get_db(), fresh)
            flash("Field %s saved." % saved["label"], "success")
            return redirect(url_for("admin.builder", screen_id=screen_id, tab=saved["tab_id"]))
        except SchemaError as exc:
            flash(str(exc), "error")
        field_values = values
        field_values.setdefault("columns", [])
    else:
        field_values = field or {"tab_id": request.args.get("tab"), "control": "text",
                                 "options": []}
    return render_template("admin/field_form.html", screen=screen, field=field,
                           values=field_values, tabs=ScreenRepository.tabs(screen),
                           controls=CONTROLS, data_types=DATA_TYPES, widths=WIDTHS,
                           colors=OPTION_COLORS, column_types=COLUMN_TYPES, admin_section="screens",
                           calc_fields=calc_operands(screen, (field or {}).get("key", "")),
                           calc_ops=CALC_OPS, calc_units=CALC_UNITS,
                           field_roles=FIELD_ROLES, status_groups=STATUS_GROUPS,
                           role_owner={f["role"]: f["label"] for f in ScreenRepository.fields(screen) if f.get("role")},
                           guessed=_guessed_role(screen, field),
                           is_status=_is_status(screen, field, field_values),
                           page_title=("Edit field" if field else "Add field"))


def _guessed_role(screen, field):
    """The role the tools guess today for a field that has none set (shown on the field form)."""
    if not field or field.get("role"):
        return ""
    from .. import roles

    for key, (label, _) in FIELD_ROLES.items():
        f = roles.field(screen, key)
        if f and f["key"] == field["key"]:
            return label
    return ""


def _is_status(screen, field, values) -> bool:
    if (values or {}).get("role") == "status":
        return True
    from ..indexing import status_field

    sf = status_field(screen)
    return bool(field and sf and sf["key"] == field["key"])


@bp.route("/screens/<screen_id>/fields/<field_id>/move", methods=["POST"])
@role_required(SUPER_ADMIN)
def field_move(screen_id, field_id):
    screen = _screen_or_404(screen_id)
    try:
        _screens().move_field(screen, field_id, _direction(), current_user.username)
    except SchemaError as exc:
        flash(str(exc), "error")
    return redirect(url_for("admin.builder", screen_id=screen_id, tab=request.form.get("tab")))


@bp.route("/screens/<screen_id>/fields/<field_id>/purge", methods=["POST"])
@role_required(SUPER_ADMIN)
def field_purge(screen_id, field_id):
    """Delete a removed field permanently, with its stored values and uploaded files."""
    import os

    screen = _screen_or_404(screen_id)
    field = ScreenRepository.field(screen, field_id)
    paths = []
    if field and field["control"] == "file" and not field.get("active", True):
        from ..records import file_metas

        records = RecordRepository(get_db(), current_app.config["UPLOAD_PATH"])
        for rec in get_db().records.find({"screen_id": screen["_id"]}, {"data." + field["key"]: 1}):
            for meta in file_metas(rec.get("data", {}).get(field["key"])):
                path = records.file_path(meta)
                if path:
                    paths.append(path)
    try:
        gone = _screens().purge_field(screen, field_id, current_user.username)
    except SchemaError as exc:
        flash(str(exc), "error")
    else:
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass
        if field and field["control"] == "file":
            get_db().attachments.delete_many({"screen_id": screen["_id"], "field": field["key"]})
        flash("Field %s deleted permanently." % gone["label"], "success")
    return redirect(_back() or url_for("admin.builder", screen_id=screen_id, tab=request.form.get("tab")))


@bp.route("/screens/<screen_id>/fields/<field_id>/flag", methods=["POST"])
@role_required(SUPER_ADMIN)
def field_flag(screen_id, field_id):
    screen = _screen_or_404(screen_id)
    try:
        _screens().set_field_flag(screen, field_id, request.form.get("flag"),
                                  request.form.get("value") == "1", current_user.username)
    except SchemaError as exc:
        flash(str(exc), "error")
    return redirect(_back() or url_for("admin.builder", screen_id=screen_id, tab=request.form.get("tab")))


def _back():
    """A Portal Management page to return to after a quick action (form field "back")."""
    target = request.form.get("back", "")
    if target.startswith("/admin/") and "//" not in target and "\\" not in target:
        return target
    return None


@bp.route("/screens/<screen_id>/preview")
@role_required(SUPER_ADMIN)
def preview(screen_id):
    from flask import current_app

    screen = _screen_or_404(screen_id)
    records = RecordRepository(get_db(), current_app.config["UPLOAD_PATH"])
    menus = MenuRepository(get_db())
    numbers = records.preview_number(menus.acronym_for(menus.for_screen(screen["_id"], "create")))
    return render_template("main/form.html", screen=screen, menu=None, parent=None,
                           record=None, values={}, errors={}, next_no=numbers, list_menu=None,
                           mode="preview", admin_section="screens",
                           page_title="Preview: %s" % screen["name"])


# ---------------- Users ----------------

def _create_user():
    from ..users import UserError, UserRepository

    try:
        u = UserRepository(get_db()).admin_create(
            request.form.get("username"), request.form.get("display_name"), request.form.get("role"),
            request.form.get("password"), created_by=current_user.username, email=request.form.get("email", ""),
            bulk_upload=request.form.get("bulk_upload") == "1")
    except UserError as exc:
        flash(str(exc), "error")
        return None
    flash("User %s created. They'll set their own password at first sign-in." % u.username, "success")
    return u


@bp.route("/users", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def users():
    from ..paging import page_args, paginate
    from ..rbac import ROLE_LABELS
    from ..users import UserRepository

    if request.method == "POST":
        if _create_user():
            return redirect(url_for("admin.users"))
        return user_new()
    q = (request.args.get("q") or "").strip().lower()
    everyone = UserRepository(get_db()).all()
    if q:
        everyone = [u for u in everyone if q in u.username.lower() or q in u.display_name.lower()
                    or q in (u.email or "").lower()]
    page, per_page = page_args()
    tool_roles = {k: features.allowed_roles(get_db(), k) for k in features.FEATURES}
    return render_template("admin/users.html", users=paginate(everyone, page, per_page),
                           total=len(everyone), page=page, page_size=per_page, q=q,
                           role_labels=ROLE_LABELS, tool_roles=tool_roles, tools=features.FEATURES,
                           admin_section="users", page_title="Users")


@bp.route("/users/new", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def user_new():
    from ..rbac import ROLE_LABELS

    if request.method == "POST" and request.endpoint == "admin.user_new" and _create_user():
        return redirect(url_for("admin.users"))
    return render_template("admin/user_new.html", role_labels=ROLE_LABELS, values=request.form,
                           admin_section="users", page_title="Add user")


@bp.route("/users/tool-access", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def tool_access():
    from ..rbac import ROLE_LABELS

    if request.method == "GET":
        return render_template("admin/tool_access.html", tools=features.FEATURES, role_labels=ROLE_LABELS,
                               tool_roles={k: features.allowed_roles(get_db(), k) for k in features.FEATURES},
                               admin_section="users", page_title="Tool access by role")

    parts = []
    for key, (label, _, _) in features.FEATURES.items():
        roles = features.save_roles(get_db(), key, request.form.getlist(key + "__roles"), current_user.username)
        parts.append("%s: Super Admins%s" % (label.split(" ", 1)[1], "".join(", " + ROLE_LABELS[r] + "s" for r in roles)))
    flash("Tool access saved. " + "; ".join(parts) + ".", "success")
    return redirect(url_for("admin.tool_access"))


@bp.route("/users/<user_id>", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def user_edit(user_id):
    from ..rbac import ROLE_LABELS
    from ..users import UserError, UserRepository

    repo = UserRepository(get_db())
    user = repo.get(user_id) or abort(404)
    if request.method == "POST":
        try:
            if request.form.get("action") == "reset_password":
                repo.admin_reset_password(user, request.form.get("password"))
                flash("Password reset. %s must change it at next sign-in." % user.username, "success")
            elif request.form.get("action") == "delete":
                repo.admin_delete(user, current_user)
                flash("User %s deleted." % user.username, "success")
                return redirect(url_for("admin.users"))
            elif request.form.get("action") == "menu_access":
                from ..perms import clean_access, clean_dashboard_off

                parents = MenuRepository(get_db()).parents()
                repo.set_menu_access(user, clean_access(request.form, [m["_id"] for m in parents]),
                                     current_user)
                repo.set_dashboard_off(user, clean_dashboard_off(request.form), current_user)
                flash("Access for %s saved." % user.username, "success")
                return redirect(url_for("admin.user_edit", user_id=user_id))
            else:
                repo.admin_update(user, request.form.get("display_name"), request.form.get("role"),
                                  request.form.get("active") == "1", acting=current_user,
                                  email=request.form.get("email", ""),
                                  bulk_upload=request.form.get("bulk_upload") == "1")
                flash("User %s updated." % user.username, "success")
            return redirect(url_for("admin.users"))
        except UserError as exc:
            flash(str(exc), "error")
    from ..perms import DASHBOARDS, LEVEL_LABELS

    return render_template("admin/user_edit.html", user=user, role_labels=ROLE_LABELS, dashboards=DASHBOARDS,
                           parents=MenuRepository(get_db()).parents(), level_labels=LEVEL_LABELS,
                           tools=features.FEATURES,
                           tool_roles={k: features.allowed_roles(get_db(), k) for k in features.FEATURES},
                           admin_section="users", page_title="Edit %s" % user.username)


@bp.route("/access", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def menu_access():
    """Matrix of users x parent menus: No access / View only / View and edit / By role."""
    from ..perms import LEVEL_LABELS, clean_access
    from ..rbac import ROLE_LABELS, SUPER_ADMIN as SA
    from ..users import User, UserRepository

    repo = UserRepository(get_db())
    parents = MenuRepository(get_db()).parents()
    users = [u for u in repo.all() if u.role != SA]
    if request.method == "POST":
        for u in users:
            prefixed = {k[len(u.id) + 1:]: v for k, v in request.form.items()
                        if k.startswith(u.id + ":")}
            access = clean_access(prefixed, [m["_id"] for m in parents])
            if access != (u.doc.get("menu_access") or {}):
                repo.set_menu_access(u, access, current_user)
        flash("Menu permissions saved.", "success")
        return redirect(url_for("admin.menu_access"))
    return render_template("admin/access.html", users=users, parents=parents,
                           level_labels=LEVEL_LABELS, role_labels=ROLE_LABELS,
                           admin_section="users", page_title="Menu permissions")


@bp.route("/access/dashboards", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def dashboard_access():
    """Matrix of users x dashboards."""
    from ..perms import DASHBOARDS, clean_dashboard_off
    from ..rbac import ROLE_LABELS, SUPER_ADMIN as SA
    from ..users import UserRepository

    repo = UserRepository(get_db())
    users = [u for u in repo.all() if u.role != SA]
    if request.method == "POST":
        for u in users:
            off = clean_dashboard_off(request.form, u.id + ":")
            if off != (u.doc.get("dashboard_off") or []):
                repo.set_dashboard_off(u, off, current_user)
        flash("Dashboard access saved.", "success")
        return redirect(url_for("admin.dashboard_access"))
    return render_template("admin/dashboard_access.html", users=users, dashboards=DASHBOARDS,
                           role_labels=ROLE_LABELS, admin_section="users", page_title="Dashboard access")


# ---------------- Menus: ledger per ticket type ----------------

@bp.route("/menus/ledgers", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def ledgers():
    menus = _menus()
    rows = []
    for node in menus.tree(include_inactive=True):
        parent = node["menu"]
        lists = [c for c in node["children"] if c.get("view") == VIEW_LIST]
        rows.append({"parent": parent, "lists": lists, "current": menus.ledger_for(parent)})
    if request.method == "POST":
        for r in rows:
            raw = request.form.get("ledger_%s" % r["parent"]["_id"])
            if raw is None:
                continue
            try:
                menus.set_ledger(r["parent"], raw or None, current_user.username)
            except MenuError as exc:
                flash("%s: %s" % (r["parent"]["name"], exc), "error")
        flash("Ledgers saved.", "success")
        return redirect(url_for("admin.ledgers"))
    return render_template("admin/ledgers.html", rows=rows, admin_section="menus",
                           page_title="Ledger per ticket type")


# ---------------- Screens: email templates, list columns ----------------

@bp.route("/screens/email-templates")
@role_required(SUPER_ADMIN)
def email_templates():
    rows = [{"screen": sc, "subject": ScreenRepository.email_settings(sc)["subject"],
             "fields": ScreenRepository.email_fields(sc)} for sc in _screens().all()]
    return render_template("admin/email_templates.html", rows=rows, admin_section="screens",
                           page_title="Email templates")


@bp.route("/screens/list-columns")
@role_required(SUPER_ADMIN)
def list_columns():
    menus = _menus()
    screens = {sc["_id"]: sc for sc in _screens().all()}
    saved = (get_db().settings.find_one({"_id": "list_columns"}) or {}).get("tables", {})
    rows = []
    for node in menus.tree(include_inactive=True):
        for c in node["children"]:
            if c.get("view") == VIEW_LIST and c.get("screen_id") in screens:
                rows.append({"parent": node["menu"], "menu": c, "screen": screens[c["screen_id"]],
                             "chosen": saved.get("list:%s" % c["screen_id"])})
    return render_template("admin/list_columns.html", rows=rows, admin_section="screens",
                           page_title="List columns")


# ---------------- Fields across every screen ----------------

FIELD_FLAGS = [("required", "Mandatory"), ("show_in_list", "In list"), ("searchable", "Searchable"),
               ("fit", "Fit"), ("locked", "Locked"), ("unique", "Unique"), ("upcoming", "Upcoming"),
               ("in_email", "In email")]
TOGGLE_FLAGS = {"required", "show_in_list", "searchable", "fit", "locked", "upcoming", "in_email"}


def _all_fields(archived: bool = False):
    q = (request.args.get("q") or "").strip().lower()
    sid, control = request.args.get("screen", ""), request.args.get("control", "")
    out = []
    for sc in _screens().all():
        if sid and str(sc["_id"]) != sid:
            continue
        tabs = {t["id"]: t["name"] for t in sc.get("tabs", [])}
        for f in ScreenRepository.fields(sc, include_archived=archived):
            if archived and f.get("active", True):
                continue
            if control and f["control"] != control:
                continue
            if q and q not in f["label"].lower() and q not in f["key"].lower():
                continue
            out.append({"screen": sc, "tab": tabs.get(f["tab_id"], ""), "f": f})
    return out


def _fields_page(template, rows, title):
    from ..paging import page_args, paginate

    page, per_page = page_args(50)
    return render_template(template, rows=paginate(rows, page, per_page), total=len(rows), page=page,
                           page_size=per_page, screens=_screens().all(), controls=CONTROLS,
                           flags=FIELD_FLAGS, toggles=TOGGLE_FLAGS, args=request.args,
                           admin_section="fields", page_title=title)


@bp.route("/fields")
@role_required(SUPER_ADMIN)
def fields():
    return _fields_page("admin/fields.html", _all_fields(), "All fields")


@bp.route("/fields/flags")
@role_required(SUPER_ADMIN)
def field_flags():
    return _fields_page("admin/field_flags.html", _all_fields(), "Field flags")


@bp.route("/fields/removed")
@role_required(SUPER_ADMIN)
def removed_fields():
    return _fields_page("admin/removed_fields.html", _all_fields(archived=True), "Removed fields")


# ---------------- Reports: Daily reporting ----------------

def _report_people():
    return sorted(({"username": u["username"], "name": u.get("display_name") or u["username"], "email": u["email"],
                    "role": u.get("role")} for u in get_db().users.find({"active": True, "email": {"$nin": [None, ""]}})),
                  key=lambda x: x["name"].lower())


@bp.route("/reports/daily", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def report_daily():
    from .. import scheduled_reports as rep
    from ..util import utcnow

    db = get_db()
    if request.method == "POST":
        try:
            rep.save(db, request.form, current_user.username)
            flash("Daily reporting saved.", "success")
            return redirect(url_for("admin.report_daily"))
        except rep.ReportError as exc:
            flash(str(exc), "error")
    cfg = rep.settings(db)
    now = utcnow()
    since, until, label = rep.window_for(cfg, rep.next_run(cfg, now) or now)
    return render_template("admin/report_daily.html", cfg=cfg, windows=rep.WINDOWS, days=rep.DAYS,
                           sections=rep.section_choices(db), picked=rep.chosen_sections(db, cfg),
                           people=_report_people(), next_run=rep.next_run(cfg, now), next_label=label,
                           runs=rep.runs(db, 5), mail_on=mailer.enabled(current_app.config["PULSE"]),
                           admin_section="reports", page_title="Daily reporting")


@bp.route("/reports/daily/switch", methods=["POST"])
@role_required(SUPER_ADMIN)
def report_switch():
    from .. import scheduled_reports as rep

    on = request.form.get("on") == "1"
    rep.set_enabled(get_db(), on, current_user.username)
    flash("Daily reporting is %s." % ("on: it runs at the scheduled time" if on else "off: nothing is sent"), "success")
    return redirect(url_for("admin.report_daily"))


@bp.route("/reports/daily/preview")
@role_required(SUPER_ADMIN)
def report_preview():
    from .. import scheduled_reports as rep
    from ..util import utcnow

    db = get_db()
    cfg = rep.settings(db)
    since, until, label = rep.window_for(cfg, utcnow())
    msg = rep.build(db, cfg, since, until, label, current_app.config["PULSE"]["app"]["name"],
                    (current_app.config["PULSE"].get("mail") or {}).get("base_url") or request.url_root)
    return msg["html"]


@bp.route("/reports/daily/send", methods=["POST"])
@role_required(SUPER_ADMIN)
def report_send_now():
    from .. import scheduled_reports as rep

    run = rep.run(get_db(), current_app.config["PULSE"], by=current_user.username)
    if run["status"] == "sent":
        flash("Report for %s sent to %d people." % (run["label"], len(run["recipients"])), "success")
    else:
        flash("Report for %s was saved but %s: %s" % (run["label"], run["status"], run["error"]), "error")
    return redirect(url_for("admin.report_daily"))


@bp.route("/reports/history")
@role_required(SUPER_ADMIN)
def report_history():
    from .. import scheduled_reports as rep

    return render_template("admin/report_history.html", runs=rep.runs(get_db(), 200),
                           admin_section="reports", page_title="Report run history")
