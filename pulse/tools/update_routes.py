"""Tools > Bulk update: pick a ticket type, time range and owner, tick tickets, set status/owner."""
from functools import wraps

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import bulk_update, features
from ..audit import record_title
from ..db import get_db
from ..indexing import status_field
from ..menus import MenuRepository
from ..paging import RANGES, parse_range
from ..perms import EDIT, menu_level, record_level
from ..records import RecordRepository, user_directory
from ..screens import ScreenRepository
from ..util import oid
from . import bp

FEATURE = "bulk_update"
RANGE_KEYS = ["today", "7d", "1m", "3m", "1y", "custom"]


def can_bulk_update(user) -> bool:
    return features.allowed(user, get_db(), FEATURE)


def update_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not can_bulk_update(current_user):
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def _records() -> RecordRepository:
    from flask import current_app

    return RecordRepository(get_db(), current_app.config["UPLOAD_PATH"])


def _ticket_types():
    """Parent menus the user may edit and that open at least one screen."""
    db = get_db()
    out = []
    for p in MenuRepository(db).parents():
        if not p.get("active", True) or menu_level(current_user, p["_id"]) < EDIT:
            continue
        sids = bulk_update.screens_of(db, p["_id"])
        if sids:
            out.append({"parent": p, "screen_ids": sids,
                        "label": ("%s %s" % (p.get("emoji") or "", p["name"])).strip()})
    return out


def _owners():
    users = user_directory()
    return sorted(((u, d["name"]) for u, d in users.items() if d["active"]), key=lambda x: x[1].lower())


def _name(username):
    d = user_directory().get(username)
    return d["name"] if d else (username or "")


def _context():
    """Filters from the query string (or the form on POST) and the matching tickets."""
    args = request.values
    types = _ticket_types()
    chosen = next((t for t in types if str(t["parent"]["_id"]) == args.get("type", "")), None)
    screens = ScreenRepository(get_db())
    ctx = {"types": types, "chosen": chosen, "owners": _owners(), "ranges": [(k, RANGES[k][0]) for k in RANGE_KEYS],
           "f": {"type": args.get("type", ""), "range": args.get("range", "7d"), "from": args.get("from", ""),
                 "to": args.get("to", ""), "user": args.get("user", ""), "status": args.get("status", ""),
                 "screen": args.get("screen", "")},
           "rows": [], "total": 0, "error": None, "screen": None, "sf": None, "screen_choices": []}
    if not chosen:
        return ctx
    choices = [s for s in (screens.get(sid) for sid in chosen["screen_ids"]) if s]
    ctx["screen_choices"] = choices
    screen = next((s for s in choices if str(s["_id"]) == ctx["f"]["screen"]), choices[0] if choices else None)
    if screen is None:
        return ctx
    ctx["screen"], ctx["sf"] = screen, status_field(screen)
    if ctx["f"]["range"] not in RANGE_KEYS:
        ctx["f"]["range"] = "7d"
    try:
        since, until, ctx["range_label"] = parse_range(ctx["f"])
    except ValueError as exc:
        ctx["error"] = str(exc).replace("An export can cover", "A search can cover")
        return ctx
    rows, total = bulk_update.find(get_db(), [screen["_id"]], since, until, ctx["f"]["user"],
                                   ctx["f"]["status"], ctx["sf"]["key"] if ctx["sf"] else "")
    ctx["rows"] = [r for r in rows if record_level(current_user, get_db(), r) >= EDIT]
    ctx["total"] = total
    return ctx


@bp.route("/update", methods=["GET", "POST"])
@update_required
def bulk_update_page():
    ctx = _context()
    if request.method == "POST":
        screen, chosen = ctx["screen"], ctx["chosen"]
        if not screen:
            abort(400)
        wanted = {str(i) for i in request.form.getlist("ids")}
        docs = [r for r in ctx["rows"] if str(r["_id"]) in wanted]
        try:
            run = bulk_update.apply(get_db(), _records(), screen, chosen["parent"], docs, current_user,
                                    status=request.form.get("new_status", ""),
                                    owner=request.form.get("new_owner", ""), owner_name=_name,
                                    owners={u for u, _ in ctx["owners"]})
        except bulk_update.UpdateError as exc:
            flash(str(exc), "error")
        else:
            flash("%s: %d ticket%s updated%s." % (run["ref"], len(run["updated"]), "" if len(run["updated"]) == 1 else "s",
                  (", %d already had these values" % len(run["unchanged"])) if run["unchanged"] else ""), "success")
            return redirect(url_for("tools.bulk_update_run", run_id=run["_id"]))
        ctx = _context()
    return render_template("tools/update.html", tools_section="update", page_title="Bulk update",
                           user_name=_name, record_title=record_title, **ctx)


@bp.route("/update/<run_id>")
@login_required
def bulk_update_run(run_id):
    run = bulk_update.get(get_db(), oid(run_id)) or abort(404)
    if menu_level(current_user, run["parent_id"]) < 1:
        abort(403)
    parent = MenuRepository(get_db()).get(run["parent_id"])
    screen = ScreenRepository(get_db()).get(run["screen_id"])
    return render_template("tools/update_run.html", run=run, parent=parent, screen=screen,
                           user_name=_name, can_update=can_bulk_update(current_user),
                           tools_section="update", page_title="Bulk update %s" % run["ref"])
