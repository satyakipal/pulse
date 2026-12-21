"""Menu-level access per user, on top of roles.

Each user may carry menu_access: {"<parent menu id>": "none" | "view" | "edit"}. A parent
menu with no entry follows the user's role (Viewer = view, Editor = edit). Super Admins
always have edit. Access to a parent menu covers its sub menus and the records created
through them.
"""
from typing import Dict, Iterable, Optional, Set

from flask import g

from .rbac import can_edit, is_super_admin

NONE, VIEW, EDIT = 0, 1, 2
LEVELS = {"none": NONE, "view": VIEW, "edit": EDIT}
LEVEL_LABELS = {"": "By role", "none": "No access", "view": "View only", "edit": "View and edit"}


def role_level(user) -> int:
    return EDIT if can_edit(user) else VIEW


def menu_level(user, parent_id) -> int:
    """Access level of a user to one parent menu (and everything under it)."""
    if user is None or not getattr(user, "is_authenticated", False):
        return NONE
    if is_super_admin(user):
        return EDIT
    chosen = (user.doc.get("menu_access") or {}).get(str(parent_id))
    return LEVELS[chosen] if chosen in LEVELS else role_level(user)


def _screen_parents(db) -> Dict:
    """screen_id -> set of parent menu ids whose sub menus open that screen (cached per request)."""
    if "pulse_screen_parents" not in g:
        out: Dict = {}
        for m in db.menus.find({"screen_id": {"$ne": None}, "parent_id": {"$ne": None}},
                               {"screen_id": 1, "parent_id": 1}):
            out.setdefault(m["screen_id"], set()).add(m["parent_id"])
        g.pulse_screen_parents = out
    return g.pulse_screen_parents


def screen_level(user, db, screen_id) -> int:
    """Best level over the parent menus that use this screen; by role if none do."""
    parents = _screen_parents(db).get(screen_id)
    if not parents:
        return EDIT if is_super_admin(user) else role_level(user)
    return max(menu_level(user, p) for p in parents)


def record_level(user, db, record: dict) -> int:
    """A record created through a sub menu follows that menu's parent; else its screen."""
    menu_id = record.get("menu_id")
    if menu_id is not None:
        menu = db.menus.find_one({"_id": menu_id}, {"parent_id": 1})
        if menu and menu.get("parent_id") is not None:
            return menu_level(user, menu["parent_id"])
    return screen_level(user, db, record["screen_id"])


def hidden_screens(user, db, screen_ids: Iterable) -> Set:
    """Screens the user may not see at all."""
    return {sid for sid in screen_ids if screen_level(user, db, sid) == NONE}


def clean_access(form, parent_ids: Iterable) -> Dict[str, str]:
    """menu_access from the user form: fields named access_<parent id>; By role is dropped."""
    out = {}
    for pid in parent_ids:
        value = form.get("access_%s" % pid, "")
        if value in LEVELS:
            out[str(pid)] = value
    return out


# ---- Dashboards: a Super Admin can hide each dashboard page from a user ----
# users.dashboard_off = ["sp", ...]; missing or empty = every dashboard is shown.
DASHBOARDS = [("overview", "Overview", "🏠", "main.home"),
              ("sp", "SP Onboarding", "🚀", "main.dashboard_sp"),
              ("entities", "Entity tickets", "🏢", "main.dashboard_entities")]
DASHBOARD_KEYS = [d[0] for d in DASHBOARDS]


def dashboard_allowed(user, key: str) -> bool:
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if is_super_admin(user):
        return True
    return key not in (user.doc.get("dashboard_off") or [])


def allowed_dashboards(user) -> list:
    return [d for d in DASHBOARDS if dashboard_allowed(user, d[0])]


def clean_dashboard_off(form, prefix: str = "") -> list:
    """Dashboards left unticked on the form (checkboxes named <prefix>dash_<key>)."""
    return [k for k in DASHBOARD_KEYS if form.get("%sdash_%s" % (prefix, k)) != "1"]


# ---- Bulk upload: a Super Admin allows it per user (users.bulk_upload). ----
def can_bulk_upload(user) -> bool:
    """Super Admins always; Editors when allowed on their user page. Viewers never."""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if is_super_admin(user):
        return True
    return can_edit(user) and bool(user.doc.get("bulk_upload"))
