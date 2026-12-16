"""Navigation modules shown in the left pane.

Operational modules are placeholders for now; their screens will be rendered
from metadata defined in Portal Management.
"""
from collections import namedtuple

from .rbac import SUPER_ADMIN, VIEWER

Module = namedtuple("Module", "slug label endpoint min_role icon phase description")

MODULES = (
    Module("dashboard", "Dashboard", "main.module", VIEWER, "grid", 4,
           "Executive and operational overview, with tabs per KPI view."),
    Module("customer-tickets", "Customer Tickets", "main.module", VIEWER, "user", 2,
           "End-user incidents, inquiries and support requests."),
    Module("issuer-tickets", "Issuer Tickets", "main.module", VIEWER, "card", 2,
           "Issue resolution and coordination with card, identity and credential issuers."),
    Module("service-provider-tickets", "Service Providers Tickets", "main.module", VIEWER,
           "link", 2, "Dependencies, escalations and tasks across external service providers."),
    Module("operation-hsm", "Operation – HSM", "main.module", VIEWER, "key", 3,
           "Key ceremonies, maintenance and health tracking for HSMs."),
    Module("operation-database", "Operation – Database", "main.module", VIEWER, "database", 3,
           "Maintenance, schema changes, backup checks and performance tuning."),
    Module("change-requests", "Change Requests", "main.module", VIEWER, "flow", 3,
           "Lifecycle, approvals and execution logs for production changes."),
    Module("portal-management", "Portal Management", "admin.index", SUPER_ADMIN, "settings", 1,
           "Users, screen schemas, fields and dropdown options."),
)

BY_SLUG = {m.slug: m for m in MODULES}
