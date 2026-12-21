"""Tools a Super Admin opens to other roles on the Users & access page.

settings {_id: <feature>, roles: [...]}. Super Admins always have every tool.
"""
from collections import OrderedDict
from typing import List

from .rbac import EDITOR, ROLE_RANK, SUPER_ADMIN, VIEWER, is_super_admin

# feature -> (label, what it does, roles that may be ticked)
FEATURES = OrderedDict([
    ("bulk_update", ("✏️ Bulk update", "Change the status or owner of many tickets at once (Tools menu).",
                     [EDITOR])),
    ("report_builder", ("🧾 Report builder", "Build monthly, weekly and custom reports from data, edit them and "
                        "generate the final report (Tools menu).", [EDITOR])),
    ("ticket_reports", ("📝 Ticket reports", "Write a Word / PDF report for one ticket (incident, component …), "
                        "section by section, and save templates (Tools menu).", [VIEWER, EDITOR])),
    ("reports", ("📰 Reports", "Read the daily reports and final monthly / weekly reports in the portal (user menu). Who gets them by email is set "
                 "in Portal Management → Reports.", [VIEWER, EDITOR])),
    ("db_browser", ("🗄️ Database browser", "Read-only view of every MongoDB collection (user menu). "
                    "Password hashes and tokens are always hidden.", [VIEWER, EDITOR])),
])


def allowed_roles(db, feature: str) -> List[str]:
    doc = db.settings.find_one({"_id": feature}) or {}
    choosable = FEATURES[feature][2]
    return [r for r in doc.get("roles", []) if r in choosable]


def save_roles(db, feature: str, roles, by: str) -> List[str]:
    choosable = FEATURES[feature][2]
    clean = sorted({r for r in roles or [] if r in choosable}, key=ROLE_RANK.get)
    db.settings.update_one({"_id": feature}, {"$set": {"roles": clean, "by": by}}, upsert=True)
    return clean


def allowed(user, db, feature: str) -> bool:
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if is_super_admin(user):
        return True
    return getattr(user, "role", None) in allowed_roles(db, feature) and getattr(user, "role", None) != SUPER_ADMIN
