"""User accounts stored in the `users` collection."""
import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Optional

from bson import ObjectId
from bson.errors import InvalidId
from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .rbac import ROLE_LABELS, ROLES, SUPER_ADMIN

log = logging.getLogger(__name__)

MIN_PASSWORD_LENGTH = 10
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,39}$")


class UserError(ValueError):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# Some Python builds (e.g. macOS's bundled Python 3.9, linked to LibreSSL) lack
# hashlib.scrypt; fall back to PBKDF2-SHA256. check_password_hash reads either.
HASH_METHOD = "scrypt" if hasattr(hashlib, "scrypt") else "pbkdf2:sha256:600000"


def hash_password(password: str) -> str:
    return generate_password_hash(password, method=HASH_METHOD)


def validate_password(password: str) -> Optional[str]:
    """Return an error message, or None when the password is acceptable."""
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        return "Password must be at least %d characters." % MIN_PASSWORD_LENGTH
    if password.isalpha() or password.isdigit():
        return "Password must mix letters with numbers or symbols."
    return None


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def clean_email(email: str) -> str:
    email = (email or "").strip()
    if email and (len(email) > 254 or not EMAIL_RE.match(email)):
        raise UserError("Enter a valid email address, e.g. name@company.com.")
    return email


class User(UserMixin):
    def __init__(self, doc: dict):
        self.doc = doc

    @property
    def id(self) -> str:
        return str(self.doc["_id"])

    def get_id(self) -> str:
        # Include a password stamp so changing the password ends other sessions.
        return "%s:%s" % (self.id, self.doc.get("session_stamp", ""))

    @property
    def username(self) -> str:
        return self.doc["username"]

    @property
    def display_name(self) -> str:
        return self.doc.get("display_name") or self.username

    @property
    def email(self) -> str:
        return self.doc.get("email") or ""

    @property
    def role(self) -> str:
        return self.doc["role"]

    @property
    def role_label(self) -> str:
        return ROLE_LABELS.get(self.role, self.role)

    @property
    def is_active(self) -> bool:
        return bool(self.doc.get("active", True))

    @property
    def must_change_password(self) -> bool:
        return bool(self.doc.get("must_change_password"))

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.doc["password_hash"], password or "")


class UserRepository:
    def __init__(self, db):
        self.col = db.users

    def get(self, user_id: str) -> Optional[User]:
        try:
            doc = self.col.find_one({"_id": ObjectId(user_id)})
        except (InvalidId, TypeError):
            return None
        return User(doc) if doc else None

    def load_for_session(self, session_id: str) -> Optional[User]:
        user_id, _, stamp = (session_id or "").partition(":")
        user = self.get(user_id)
        if user is None or user.doc.get("session_stamp", "") != stamp:
            return None
        return user

    def find_by_username(self, username: str) -> Optional[User]:
        doc = self.col.find_one({"username_lower": (username or "").strip().lower()})
        return User(doc) if doc else None

    def create(self, username: str, password: str, role: str, display_name: str = "",
               created_by: Optional[str] = None, must_change_password: bool = False) -> User:
        if role not in ROLES:
            raise ValueError("Unknown role %r" % role)
        username = username.strip()
        now = utcnow()
        doc = {
            "username": username,
            "username_lower": username.lower(),
            "display_name": display_name or username,
            "password_hash": hash_password(password),
            "role": role,
            "active": True,
            "must_change_password": must_change_password,
            "session_stamp": str(ObjectId()),
            "created_at": now,
            "updated_at": now,
            "created_by": created_by,
            "last_login_at": None,
        }
        doc["_id"] = self.col.insert_one(doc).inserted_id
        return User(doc)

    def set_password(self, user: User, password: str, must_change: bool = False) -> None:
        self.col.update_one(
            {"_id": user.doc["_id"]},
            {"$set": {
                "password_hash": hash_password(password),
                "must_change_password": must_change,
                "session_stamp": str(ObjectId()),
                "updated_at": utcnow(),
            }},
        )
        user.doc.update(self.col.find_one({"_id": user.doc["_id"]}))

    def record_login(self, user: User) -> None:
        self.col.update_one({"_id": user.doc["_id"]}, {"$set": {"last_login_at": utcnow()}})

    def active_super_admin_exists(self) -> bool:
        return self.col.count_documents({"role": SUPER_ADMIN, "active": True}, limit=1) > 0


    # ---- administration (Portal Management > Users) ----
    def all(self) -> list:
        return [User(d) for d in self.col.find().sort("username_lower", 1)]

    def admin_create(self, username: str, display_name: str, role: str, password: str,
                     created_by: str, email: str = "", bulk_upload: bool = False) -> User:
        username = (username or "").strip()
        if not USERNAME_RE.match(username):
            raise UserError("Username must be 2-40 characters: letters, digits, dot, dash or underscore.")
        if role not in ROLES:
            raise UserError("Choose a role.")
        if self.find_by_username(username):
            raise UserError("That username is already taken.")
        error = validate_password(password)
        if error:
            raise UserError(error)
        email = clean_email(email)
        user = self.create(username, password, role, display_name=(display_name or "").strip(),
                           created_by=created_by, must_change_password=True)
        if email or bulk_upload:
            extra = {"email": email, "bulk_upload": bool(bulk_upload)}
            self.col.update_one({"_id": user.doc["_id"]}, {"$set": extra})
            user.doc.update(extra)
        return user

    def admin_update(self, user: User, display_name: str, role: str, active: bool,
                     acting: User, email: Optional[str] = None,
                     bulk_upload: Optional[bool] = None) -> None:
        if role not in ROLES:
            raise UserError("Choose a role.")
        losing_admin = user.role == SUPER_ADMIN and (role != SUPER_ADMIN or not active)
        if losing_admin and user.id == acting.id:
            raise UserError("You can't remove your own Super Admin access or disable yourself.")
        if losing_admin and self.col.count_documents({"role": SUPER_ADMIN, "active": True}) <= 1:
            raise UserError("At least one active Super Admin is required.")
        changes = {"display_name": (display_name or "").strip() or user.username, "role": role,
                   "active": bool(active), "updated_at": utcnow(), "updated_by": acting.username}
        if email is not None:
            changes["email"] = clean_email(email)
        if bulk_upload is not None:
            changes["bulk_upload"] = bool(bulk_upload)
        if not active or role != user.role:
            changes["session_stamp"] = str(ObjectId())  # sign the user out everywhere
        self.col.update_one({"_id": user.doc["_id"]}, {"$set": changes})

    def admin_delete(self, user: User, acting: User) -> None:
        """Delete an account. Records keep the username they stored (shown as written)."""
        if user.id == acting.id:
            raise UserError("You can't delete your own account.")
        if user.role == SUPER_ADMIN and self.col.count_documents(
                {"role": SUPER_ADMIN, "active": True, "_id": {"$ne": user.doc["_id"]}}) < 1:
            raise UserError("At least one active Super Admin is required. "
                            "Make another user Super Admin before deleting this one.")
        self.col.delete_one({"_id": user.doc["_id"]})

    def set_menu_access(self, user: User, access: dict, acting: User) -> None:
        """Per-parent-menu access: {"<menu id>": "none" | "view" | "edit"}; missing = by role."""
        self.col.update_one({"_id": user.doc["_id"]}, {"$set": {
            "menu_access": access, "updated_at": utcnow(), "updated_by": acting.username}})
        user.doc["menu_access"] = access

    def set_dashboard_off(self, user: User, keys: list, acting: User) -> None:
        """Dashboards hidden from this user (empty = all shown)."""
        self.col.update_one({"_id": user.doc["_id"]}, {"$set": {
            "dashboard_off": list(keys), "updated_at": utcnow(), "updated_by": acting.username}})
        user.doc["dashboard_off"] = list(keys)

    def set_list_columns(self, user: User, table: str, columns: Optional[list]) -> None:
        """Columns a user chose to show in one list table; None goes back to the default."""
        path = "list_columns." + table.replace(".", "_").replace("$", "_")
        if columns is None:
            self.col.update_one({"_id": user.doc["_id"]}, {"$unset": {path: ""}})
            user.doc.get("list_columns", {}).pop(table, None)
        else:
            cols = [str(c)[:80] for c in columns][:200]
            self.col.update_one({"_id": user.doc["_id"]}, {"$set": {path: cols}})
            user.doc.setdefault("list_columns", {})[table] = cols

    def admin_reset_password(self, user: User, password: str) -> None:
        error = validate_password(password)
        if error:
            raise UserError(error)
        self.set_password(user, password, must_change=True)


def seed_bootstrap_admin(db, cfg: dict) -> Optional[User]:
    """Create the bootstrap Super Admin when no active Super Admin exists."""
    repo = UserRepository(db)
    if repo.active_super_admin_exists():
        return None
    username = (cfg.get("username") or "").strip()
    password = cfg.get("password") or ""
    if not username or not password:
        log.warning("No active Super Admin and bootstrap_admin is not configured; "
                    "set bootstrap_admin.username and password in config.yaml")
        return None
    existing = repo.find_by_username(username)
    if existing:
        # The account exists but was demoted or disabled: restore it.
        repo.col.update_one({"_id": existing.doc["_id"]},
                            {"$set": {"role": SUPER_ADMIN, "active": True, "updated_at": utcnow()}})
        repo.set_password(existing, password, must_change=True)
        log.warning("Restored bootstrap Super Admin %r", username)
        return existing
    user = repo.create(username, password, SUPER_ADMIN,
                       display_name=cfg.get("display_name") or "Super Admin",
                       created_by="bootstrap", must_change_password=True)
    log.warning("Seeded bootstrap Super Admin %r; the password must be changed at first sign-in",
                username)
    return user

