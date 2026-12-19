"""Roles and access checks, enforced on routes and in templates."""
from functools import wraps

from flask import abort
from flask_login import current_user, login_required

VIEWER = "viewer"
EDITOR = "editor"
SUPER_ADMIN = "super_admin"

# Higher rank inherits everything below it.
ROLE_RANK = {VIEWER: 1, EDITOR: 2, SUPER_ADMIN: 3}
ROLE_LABELS = {VIEWER: "Viewer", EDITOR: "Editor", SUPER_ADMIN: "Super Admin"}
ROLES = tuple(ROLE_RANK)


def has_role(user, minimum: str) -> bool:
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    return ROLE_RANK.get(getattr(user, "role", None), 0) >= ROLE_RANK[minimum]


def can_edit(user) -> bool:
    return has_role(user, EDITOR)


def is_super_admin(user) -> bool:
    return has_role(user, SUPER_ADMIN)


def role_required(minimum: str):
    """Require sign-in and at least `minimum` role; 403 otherwise."""
    if minimum not in ROLE_RANK:
        raise ValueError("Unknown role %r" % minimum)

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not has_role(current_user, minimum):
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator
