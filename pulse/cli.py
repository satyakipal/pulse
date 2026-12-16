"""Command-line helpers: flask --app wsgi <command>"""
import click
from flask import Flask

from .db import get_db
from .menus import VIEW_CREATE, VIEW_LIST, MenuRepository
from .screens import ScreenRepository


def _opts(*labels):
    return [{"value": l.lower().replace(" ", "_"), "label": l, "active": True} for l in labels]


def seed_incident_example(db) -> bool:
    """Create an example Incident Management menu and Incident screen. Skips if present."""
    screens, menus = ScreenRepository(db), MenuRepository(db)
    if screens.by_slug("incident"):
        return False
    s = screens.create("Incident", "Incident", "P1 and P2 incidents", user="seed")
    general = s["tabs"][0]["id"]
    cat = screens.add_tab(s, "Categorization & Impact", "seed")["id"]
    time = screens.add_tab(s, "Timeline & SLAs", "seed")["id"]
    rca = screens.add_tab(s, "Investigation & RCA", "seed")["id"]
    docs = screens.add_tab(s, "Documents & Reports", "seed")["id"]

    def add(tab, label, control, **kw):
        values = {"tab_id": tab, "label": label, "control": control}
        values.update(kw)
        screens.save_field(s, values, user="seed")

    add(general, "Incident Number (INC No)", "auto_number", key="inc_no", prefix="INC",
        show_in_list="1", searchable="1")
    add(general, "Reference Number (Ref No)", "text", key="ref_no", show_in_list="1", searchable="1")
    add(general, "Reference Type", "dropdown", key="ref_type",
        options=_opts("Jira", "ServiceNow", "Email", "Other"), default="jira")
    add(general, "Severity", "dropdown", key="severity", required="1", show_in_list="1",
        searchable="1", options=_opts("P1", "P2"), default="p1")
    add(general, "Status", "dropdown", key="status", show_in_list="1", searchable="1",
        options=_opts("Open", "In Progress", "Resolved", "Closed"), default="open")
    add(general, "Title", "text", key="title", required="1", width="full", show_in_list="1",
        searchable="1", max_char="200")
    add(cat, "Category", "dropdown", key="category",
        options=_opts("Application", "Network", "HSM", "Database", "Third party"))
    add(cat, "Affected Service", "text", key="affected_service", searchable="1")
    add(cat, "Customer Impact", "radio", key="customer_impact",
        options=_opts("None", "Partial", "Full outage"))
    add(cat, "Impact Summary", "textarea", key="impact_summary", width="full")
    add(time, "Detected At", "datetime", key="detected_at", required="1", show_in_list="1")
    add(time, "Resolved At", "datetime", key="resolved_at")
    add(time, "SLA Breached", "checkbox", key="sla_breached", placeholder="SLA was breached")
    add(rca, "Root Cause", "markdown", key="root_cause")
    add(rca, "Corrective Actions", "markdown", key="corrective_actions")
    add(docs, "RCA Document", "file", key="rca_document", accept=".pdf")
    add(docs, "Incident Report", "file", key="incident_report", accept=".pdf")

    parent = menus.create("Incident Management", "🚨", "Track P1 and P2 incidents", user="seed")
    menus.create("Create Incident", "📝", "Log a new P1 or P2 incident", parent_id=parent["_id"],
                 view=VIEW_CREATE, screen_id=s["_id"], user="seed")
    menus.create("List Incident", "📋", "Search and review incidents", parent_id=parent["_id"],
                 view=VIEW_LIST, screen_id=s["_id"], user="seed")
    return True


def register(app: Flask) -> None:
    @app.cli.command("seed-example")
    def seed_example():
        """Create an example Incident Management menu and screen to explore the builder."""
        if seed_incident_example(get_db()):
            click.echo("Created Incident Management menu and Incident screen.")
        else:
            click.echo("An 'incident' screen already exists; nothing changed.")
