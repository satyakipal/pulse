"""Navigation menus, created by Super Admins.

A parent menu groups sub menus in the sidebar. Each sub menu opens one view
(create form, list table or a placeholder) of one screen definition.
"""
import re
from typing import Dict, List, Optional

from pymongo import ASCENDING

from .util import oid, slugify, utcnow

VIEW_CREATE = "create"
VIEW_LIST = "list"
VIEW_PLACEHOLDER = "placeholder"
VIEW_LABELS = {
    VIEW_CREATE: "Create form",
    VIEW_LIST: "List & search",
    VIEW_PLACEHOLDER: "Placeholder (built later)",
}

EMOJI_CHOICES = [
    "🚨", "🔥", "⚠️", "🛠️", "🧯", "📋", "📝", "📄", "📁", "🗂️", "📊", "📈",
    "🎫", "💳", "🏦", "🤝", "🔐", "🔑", "🛡️", "🗄️", "💾", "🖥️", "🌐", "☁️",
    "⚙️", "🔧", "🔄", "✅", "⏱️", "📅", "🔔", "📣", "👥", "👤", "🧭", "🏷️",
    "🔍", "📦", "🚀", "🧪", "💡", "⭐",
]

MAX_NAME = 60
MAX_DESCRIPTION = 200


class MenuError(ValueError):
    pass


def default_acronym(name: str) -> str:
    """'Incident Management' -> 'IM'; 'Changes' -> 'CHA'."""
    words = re.findall(r"[A-Za-z0-9]+", name or "")
    if len(words) >= 2:
        return "".join(w[0] for w in words[:3]).upper()
    return (words[0][:3] if words else "REC").upper()


def clean_acronym(raw: str, name: str) -> str:
    acronym = (raw or "").strip().upper() or default_acronym(name)
    if not re.match(r"^[A-Z0-9]{2,3}$", acronym):
        raise MenuError("Acronym must be 2 or 3 letters or digits, e.g. IM.")
    return acronym


class MenuRepository:
    def __init__(self, db):
        self.db = db
        self.col = db.menus

    @staticmethod
    def ensure_indexes(db) -> None:
        db.menus.create_index([("slug", ASCENDING)], unique=True, name="uniq_slug")
        db.menus.create_index([("parent_id", ASCENDING), ("order", ASCENDING)], name="parent_order")

    # ---- reads ----
    def get(self, menu_id) -> Optional[dict]:
        _id = oid(menu_id)
        return self.col.find_one({"_id": _id}) if _id else None

    def by_slug(self, slug: str) -> Optional[dict]:
        return self.col.find_one({"slug": slug})

    def parents(self) -> List[dict]:
        return list(self.col.find({"parent_id": None}).sort("order", ASCENDING))

    def children(self, parent_id) -> List[dict]:
        return list(self.col.find({"parent_id": parent_id}).sort("order", ASCENDING))

    def tree(self, include_inactive: bool = False) -> List[Dict]:
        out = []
        for parent in self.parents():
            if not include_inactive and not parent.get("active", True):
                continue
            kids = [c for c in self.children(parent["_id"])
                    if include_inactive or c.get("active", True)]
            out.append({"menu": parent, "children": kids})
        return out

    def acronym_for(self, menu: Optional[dict]) -> str:
        """Acronym of a menu's parent (or of the menu itself if it is a parent)."""
        if not menu:
            return "REC"
        parent = menu if menu.get("parent_id") is None else self.get(menu["parent_id"])
        if not parent:
            return "REC"
        return parent.get("acronym") or default_acronym(parent["name"])

    def ledger_for(self, parent: dict) -> Optional[dict]:
        """The parent menu's ledger: the list sub menu the Super Admin picked, else its first
        active list sub menu. Used to search older tickets by time frame."""
        kids = [c for c in self.children(parent["_id"]) if c.get("active", True) and c.get("view") == VIEW_LIST]
        chosen = parent.get("ledger_id")
        return next((c for c in kids if c["_id"] == chosen), None) or (kids[0] if kids else None)

    def set_ledger(self, parent: dict, ledger_id, user: str = "") -> None:
        kid = self.get(ledger_id) if ledger_id else None
        if kid is not None and (kid.get("parent_id") != parent["_id"] or kid.get("view") != VIEW_LIST):
            raise MenuError("The ledger must be one of this menu's list sub menus.")
        self.col.update_one({"_id": parent["_id"]}, {"$set": {
            "ledger_id": kid["_id"] if kid else None, "updated_at": utcnow(), "updated_by": user}})

    def for_screen(self, screen_id, view: str) -> Optional[dict]:
        return self.col.find_one({"screen_id": screen_id, "view": view, "active": True})

    # ---- writes ----
    def _validate(self, name: str, emoji: str, description: str) -> None:
        if not name or not name.strip():
            raise MenuError("Name is required.")
        if len(name) > MAX_NAME:
            raise MenuError("Name must be %d characters or fewer." % MAX_NAME)
        if len(description or "") > MAX_DESCRIPTION:
            raise MenuError("Description must be %d characters or fewer." % MAX_DESCRIPTION)
        if len(emoji or "") > 16:
            raise MenuError("Pick a single emoji.")

    def _unique_slug(self, name: str) -> str:
        base = slugify(name)
        slug, n = base, 2
        while self.col.find_one({"slug": slug}) or slug in ("admin", "login", "logout"):
            slug, n = "%s-%d" % (base, n), n + 1
        return slug

    def _next_order(self, parent_id) -> int:
        last = list(self.col.find({"parent_id": parent_id}).sort("order", -1).limit(1))
        return (last[0]["order"] + 1) if last else 1

    def create(self, name: str, emoji: str = "", description: str = "", parent_id=None,
               view: str = VIEW_PLACEHOLDER, screen_id=None, user: str = "",
               acronym: str = "") -> dict:
        name, description = (name or "").strip(), (description or "").strip()
        self._validate(name, emoji, description)
        if parent_id is not None:
            parent = self.get(parent_id)
            if parent is None or parent.get("parent_id") is not None:
                raise MenuError("Choose a parent menu.")
            parent_id = parent["_id"]
            self._check_view(view, screen_id)
        now = utcnow()
        doc = {
            "name": name, "emoji": (emoji or "").strip(), "description": description,
            "slug": self._unique_slug(name), "parent_id": parent_id,
            "order": self._next_order(parent_id), "active": True,
            "view": view if parent_id else None,
            "screen_id": oid(screen_id) if parent_id and screen_id else None,
            "acronym": None if parent_id else clean_acronym(acronym, name),
            "created_at": now, "updated_at": now, "created_by": user, "updated_by": user,
        }
        doc["_id"] = self.col.insert_one(doc).inserted_id
        return doc

    def _check_view(self, view: str, screen_id) -> None:
        if view not in VIEW_LABELS:
            raise MenuError("Choose what the sub menu opens.")
        if view in (VIEW_CREATE, VIEW_LIST):
            if not screen_id or not self.db.screens.find_one({"_id": oid(screen_id)}):
                raise MenuError("Choose the screen this sub menu uses.")

    def update(self, menu: dict, name: str, emoji: str, description: str, active: bool,
               view: Optional[str] = None, screen_id=None, user: str = "",
               acronym: Optional[str] = None) -> None:
        name, description = (name or "").strip(), (description or "").strip()
        self._validate(name, emoji, description)
        changes = {"name": name, "emoji": (emoji or "").strip(), "description": description,
                   "active": bool(active), "updated_at": utcnow(), "updated_by": user}
        if menu.get("parent_id") is None:
            changes["acronym"] = clean_acronym(acronym if acronym is not None
                                               else menu.get("acronym"), name)
        if menu.get("parent_id") is not None:
            self._check_view(view, screen_id)
            changes["view"] = view
            changes["screen_id"] = oid(screen_id) if screen_id else None
        self.col.update_one({"_id": menu["_id"]}, {"$set": changes})

    def move(self, menu: dict, direction: int) -> None:
        siblings = list(self.col.find({"parent_id": menu.get("parent_id")}).sort("order", ASCENDING))
        ids = [s["_id"] for s in siblings]
        i = ids.index(menu["_id"])
        j = i + (1 if direction > 0 else -1)
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
            for order, _id in enumerate(ids, start=1):
                self.col.update_one({"_id": _id}, {"$set": {"order": order}})

    def delete(self, menu: dict) -> None:
        if menu.get("parent_id") is None and self.col.count_documents({"parent_id": menu["_id"]}):
            raise MenuError("Delete or move this menu's sub menus first.")
        self.col.delete_one({"_id": menu["_id"]})
