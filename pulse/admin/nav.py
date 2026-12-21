"""Portal Management layout: four areas as tabs, each with its own row of pages."""
from typing import Dict, List, Optional

AREAS = [
    ("users", "Users", [("admin.users", "All users"), ("admin.user_new", "Add user"),
                        ("admin.menu_access", "Menu permissions"), ("admin.dashboard_access", "Dashboard access"),
                        ("admin.tool_access", "Tool access by role")]),
    ("menus", "Menus", [("admin.menus", "Parent & sub menus"), ("admin.ledgers", "Ledger per ticket type")]),
    ("screens", "Screens", [("admin.screens", "All screens"), ("admin.email_templates", "Email templates"),
                            ("admin.list_columns", "List columns")]),
    ("fields", "Fields", [("admin.fields", "All fields"), ("admin.field_flags", "Field flags"),
                          ("admin.removed_fields", "Removed fields")]),
    ("reports", "Reports", [("admin.report_daily", "Daily reporting"), ("admin.report_history", "Run history")]),
    ("backups", "Backups", [("admin.backups", "Status"), ("admin.backup_history", "History"),
                            ("admin.backup_folders", "Folders"), ("admin.backup_recovery", "Recovery"),
                            ("admin.backup_settings", "Settings")]),
    ("system", "System", [("admin.system_health", "System health"), ("admin.beta_mode", "Beta mode")]),
]

# Pages that belong to an area without a pill of their own.
EXTRA = {"admin.user_edit": ("users", "admin.users"), "admin.menu_form": ("menus", "admin.menus"),
         "admin.builder": ("screens", "admin.screens"), "admin.preview": ("screens", "admin.screens"),
         "admin.email_template": ("screens", "admin.email_templates"),
         "admin.field_form": ("fields", "admin.fields"), "admin.index": ("users", "admin.users"),
         "admin.backup_run": ("backups", "admin.backup_history")}


def locate(endpoint: Optional[str]) -> Optional[Dict]:
    """{area, page} for an admin endpoint, or None outside Portal Management."""
    for key, _, pages in AREAS:
        if any(ep == endpoint for ep, _ in pages):
            return {"area": key, "page": endpoint}
    if endpoint in EXTRA:
        area, page = EXTRA[endpoint]
        return {"area": area, "page": page}
    return None


def tabs() -> List:
    return AREAS
