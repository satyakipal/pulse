"""Read-only database browser: who may open it, and safe find/count over any collection.

Only find and count are ever run. Secrets (password hashes, tokens) are masked.
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from bson import json_util
from bson.errors import InvalidId
from bson.objectid import ObjectId

from .rbac import ROLES, SUPER_ADMIN, is_super_admin

SETTINGS_ID = "db_browser"
MAX_MS = 5000                       # every query stops after 5 seconds
HIDDEN = "••• hidden"
_SECRET_RX = re.compile(r"password|passwd|secret|token|hash|api_?key", re.I)
_BLOCKED_OPS = {"$where", "$function", "$accumulator", "$expr"}


class QueryError(ValueError):
    pass


# ---- Access: Super Admin always; other roles when ticked in User management. ----
def allowed_roles(db) -> List[str]:
    doc = db.settings.find_one({"_id": SETTINGS_ID}) or {}
    return [r for r in doc.get("roles", []) if r in ROLES and r != SUPER_ADMIN]


def save_roles(db, roles, by: str) -> List[str]:
    clean = [r for r in ROLES if r in set(roles or []) and r != SUPER_ADMIN]
    db.settings.update_one({"_id": SETTINGS_ID}, {"$set": {"roles": clean, "by": by}}, upsert=True)
    return clean


def can_browse(user, db) -> bool:
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    return is_super_admin(user) or getattr(user, "role", None) in allowed_roles(db)


# ---- Reading ----
def collections(db) -> List[Dict[str, Any]]:
    rows = []
    for name in sorted(n for n in db.list_collection_names() if not n.startswith("system.")):
        coll = db[name]
        rows.append({"name": name, "count": coll.estimated_document_count(),
                     "indexes": len(list(coll.list_indexes()))})
    return rows


def _check(node) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k in _BLOCKED_OPS:
                raise QueryError("%s is not allowed in the browser." % k)
            _check(v)
    elif isinstance(node, list):
        for v in node:
            _check(v)


def parse_filter(text: str) -> Dict[str, Any]:
    """A MongoDB filter in JSON, e.g. {"number": "12-26-INC-001"} or {"_id": {"$oid": "..."}}."""
    text = (text or "").strip()
    if not text:
        return {}
    try:
        query = json_util.loads(text)
    except Exception:
        raise QueryError('The filter must be JSON, for example {"number": "12-26-INC-001"}.')
    if not isinstance(query, dict):
        raise QueryError("The filter must be a JSON object { ... }.")
    _check(query)
    return query


def find(db, name: str, query: Dict[str, Any], page: int, per_page: int) -> Tuple[List[dict], int]:
    coll = db[name]
    if query:
        total = coll.count_documents(query, maxTimeMS=MAX_MS)
    else:
        total = coll.estimated_document_count()
    cur = coll.find(query).sort("_id", -1).skip((page - 1) * per_page).limit(per_page)
    try:
        cur = cur.max_time_ms(MAX_MS)
    except Exception:  # mongomock
        pass
    return [mask(d) for d in cur], total


def one(db, name: str, doc_id: str) -> Optional[dict]:
    try:
        key: Any = ObjectId(doc_id)
    except (InvalidId, TypeError):
        key = doc_id
    doc = db[name].find_one({"_id": key}) or (db[name].find_one({"_id": doc_id}) if key != doc_id else None)
    return mask(doc) if doc else None


def mask(node):
    if isinstance(node, dict):
        return {k: (HIDDEN if _SECRET_RX.search(str(k)) and v not in (None, "") else mask(v))
                for k, v in node.items()}
    if isinstance(node, list):
        return [mask(v) for v in node]
    return node


def to_json(doc) -> str:
    return json_util.dumps(doc, indent=2, ensure_ascii=False,
                           json_options=json_util.RELAXED_JSON_OPTIONS)


def preview(doc: dict, limit: int = 160) -> str:
    """One line of the document without _id, for the list."""
    text = json_util.dumps({k: v for k, v in doc.items() if k != "_id"}, ensure_ascii=False,
                           json_options=json_util.RELAXED_JSON_OPTIONS)
    return text if len(text) <= limit else text[:limit] + "…"


def id_text(doc: dict) -> str:
    v = doc.get("_id")
    return str(v)
