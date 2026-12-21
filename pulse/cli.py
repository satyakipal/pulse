"""Command-line helpers: flask --app wsgi <command>"""
import click
from flask import Flask

from .db import get_db
from .menus import VIEW_CREATE, VIEW_LIST, MenuRepository
from .screens import ScreenRepository


def _opts(*labels):
    """Labels, optionally 'Label|colour'."""
    out = []
    for item in labels:
        label, _, color = item.partition("|")
        out.append({"value": label.lower().replace(" ", "_"), "label": label, "active": True,
                    "color": color})
    return out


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

    add(general, "Incident Number (INC No)", "auto_number", key="inc_no",
        show_in_list="1", searchable="1")
    add(general, "Reference Number (Ref No)", "text", key="ref_no", show_in_list="1", searchable="1")
    add(general, "Reference Type", "dropdown", key="ref_type",
        options=_opts("Jira", "ServiceNow", "Email", "Other"), default="jira")
    add(general, "Severity", "dropdown", key="severity", required="1", show_in_list="1",
        searchable="1", options=_opts("P1|red", "P2|blue"), default="p1")
    add(general, "Status", "dropdown", key="status", show_in_list="1", searchable="1",
        options=_opts("Open|indigo", "In Progress|amber", "Resolved|green", "Closed|grey"), default="open")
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

    parent = menus.create("Incident Management", "🚨", "Track P1 and P2 incidents", user="seed",
                          acronym="IM")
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

    register_cleanup(app)
    register_reset(app)
    from .backup_cli import register_backup

    register_backup(app)
    from .readiness import register as register_readiness

    register_readiness(app)


CLEANUP_COLLECTIONS = ("menus", "screens", "records", "counters", "attachments", "audit",
                       "notifications", "bulk_uploads", "bulk_templates", "bulk_updates", "report_runs",
                       "rb_reports", "rb_versions", "rb_finals", "ticket_reports", "tr_templates")


def _empty_dir(root: str) -> int:
    """Delete everything inside root (not root itself); returns the number of entries."""
    import os
    import shutil

    removed = 0
    if root and os.path.isdir(root):
        for entry in os.listdir(root):
            path = os.path.join(root, entry)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
            removed += 1
    return removed


def cleanup_test_data(db, upload_root: str) -> dict:
    """Delete menus, screens, records, audit, notifications and uploaded files. Keeps users."""
    counts = {name: db[name].delete_many({}).deleted_count for name in CLEANUP_COLLECTIONS}
    counts["upload_entries"] = _empty_dir(upload_root)
    return counts


def register_cleanup(app: Flask) -> None:
    @app.cli.command("cleanup-data")
    @click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
    def cleanup_data(yes):
        """Delete all menus, screens, records and uploaded files. Users are kept."""
        cfg = app.config["PULSE"]
        upload_root = app.config["UPLOAD_PATH"]
        click.echo("Database: %s on %s" % (cfg["mongo"]["db_name"], cfg["mongo"]["uri"]))
        click.echo("Uploads:  %s" % upload_root)
        click.echo("This deletes ALL menus, screens, records and attachments. Users are kept.")
        if not yes and not click.confirm("Continue?", default=False):
            click.echo("Cancelled; nothing deleted.")
            return
        counts = cleanup_test_data(get_db(), upload_root)
        for name, n in counts.items():
            click.echo("  %-15s %d removed" % (name, n))
        click.echo("Done.")


RESET_COLLECTIONS = ("records", "counters", "attachments", "audit", "notifications", "exports",
                     "bulk_uploads", "bulk_updates", "report_runs", "rb_reports", "rb_versions",
                     "rb_finals", "ticket_reports", "backup_runs")  # upload / ticket report templates are kept


def reset_for_golive(db, upload_root: str, clear_options: bool = False, backup_dir: str = "",
                     export_root: str = "") -> dict:
    """Remove test data before go-live. Keeps users and their permissions, menus, screens, tabs,
    fields, dropdown values, settings (tool access, email templates, daily reporting), bulk upload
    templates and the Report builder layout.

    Deletes records, record-number counters (numbering restarts at 001), attachments,
    audit trail, notifications, bulk uploads and bulk updates, daily report runs, Report builder
    reports and their history, uploaded files and export files. With clear_options, also empties the
    option list of every dropdown, radio and multi-select field (table columns keep theirs),
    ready to be filled again with "Paste values". With backup_dir, everything removed is
    first written there as JSON.
    """
    import json
    import os

    from bson import json_util

    if backup_dir:
        os.makedirs(backup_dir, exist_ok=True)
        for name in RESET_COLLECTIONS + (("screens",) if clear_options else ()):
            with open(os.path.join(backup_dir, name + ".json"), "w", encoding="utf-8") as fh:
                json.dump(list(db[name].find()), fh, default=json_util.default)
        # uploaded files (ticket attachments, comment files, ticket report images) as one archive
        if upload_root and os.path.isdir(upload_root) and os.listdir(upload_root):
            import shutil

            shutil.make_archive(os.path.join(backup_dir, "uploads"), "gztar", upload_root)
    # the Report builder's layout is structure, like screens: kept
    counts = {name: db[name].delete_many({"layout": {"$ne": True}} if name == "rb_reports" else {}).deleted_count
              for name in RESET_COLLECTIONS}
    cleared = 0
    if clear_options:
        from .screens import OPTION_CONTROLS

        for screen in db.screens.find():
            fields = screen.get("fields", [])
            touched = False
            for f in fields:
                if f.get("control") in OPTION_CONTROLS and f.get("options"):
                    f["options"] = []
                    f["default"] = None
                    cleared += 1
                    touched = True
            if touched:
                db.screens.update_one({"_id": screen["_id"]}, {"$set": {"fields": fields}})
    counts["option_lists_cleared"] = cleared
    counts["upload_entries"] = _empty_dir(upload_root)
    if export_root and os.path.abspath(export_root) != os.path.abspath(upload_root):
        counts["export_files"] = _empty_dir(export_root)
    db.users.update_many({}, {"$unset": {"list_columns": ""}})
    # run-state left by test runs: last daily report status, export-worker heartbeat
    db.settings.update_one({"_id": "report_daily"}, {"$unset": {"last_run_at": "", "last_status": "", "last_error": ""}})
    db.settings.delete_one({"_id": "export_worker"})
    db.settings.delete_many({"_id": {"$in": ["backup_state", "backup_worker", "system_health"]}})
    counts["report_layout_sections"] = _blank_layout(db)
    return counts


def _blank_layout(db) -> int:
    """The Report builder layout is kept (sections, settings, status-grid rows); its preview
    numbers came from test data, so they are emptied and refill the next time it is opened."""
    lay = db.rb_reports.find_one({"layout": True})
    if not lay:
        return 0
    for s in lay.get("sections", []):
        s["content"] = {"kpis": [], "tables": {}, "chart": None}
        s["rev"] = 0
        for k in ("owner", "edited_by"):
            s[k] = ""
        s["edited_at"], s["final"], s["state"] = None, None, "todo"
    db.rb_reports.update_one({"_id": lay["_id"]}, {"$set": {"sections": lay.get("sections", []), "needs_fill": True}})
    return len(lay.get("sections", []))


def register_reset(app: Flask) -> None:
    @app.cli.command("export-worker")
    @click.option("--once", is_flag=True, help="Run the queued exports, then exit.")
    def export_worker_command(once):
        """Build queued Excel exports (longer than 100 days) and delete expired ones.

        Keep it running as a service: deploy/pulse-worker.service."""
        import logging

        from .jobs import work

        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        click.echo("Export worker started%s." % (" (once)" if once else ""))
        n = work(app, once=once)
        click.echo("Done: %d export(s)." % n)

    @app.cli.command("send-report")
    @click.option("--no-email", is_flag=True, help="Build and keep the report without emailing it.")
    def send_report_command(no_email):
        """Build the daily report for its time range now and email it to the chosen people."""
        from .scheduled_reports import run

        doc = run(get_db(), app.config["PULSE"], by="cli", send=not no_email)
        click.echo("Report %s: %s%s" % (doc["label"], doc["status"], (" (%s)" % doc["error"]) if doc["error"] else ""))

    @app.cli.command("reindex-records")
    def reindex_records_command():
        """Refresh the search keys, status group and closed date stored on every record.

        Run once after upgrading to this version, and after renaming Status options or
        adding an ID-like field (Ref ID, Jira ID...) to a screen with existing records."""
        from .indexing import reindex_records
        from .records import RecordRepository

        db = get_db()
        RecordRepository.ensure_indexes(db)
        click.echo("Reindexing %d records…" % db.records.estimated_document_count())
        n = reindex_records(db, echo=click.echo)
        click.echo("Done: %d records updated." % n)

    @app.cli.command("reset-for-golive")
    @click.option("--clear-options", is_flag=True,
                  help="Also empty the value lists of dropdown, radio and multi-select fields.")
    @click.option("--backup-dir", default="", help="Write everything removed to this folder as JSON first.")
    @click.option("--yes", is_flag=True, help="Skip the confirmation prompt.")
    @click.option("--dry-run", is_flag=True, help="Only show what would be deleted and kept.")
    def reset_cmd(clear_options, backup_dir, yes, dry_run):
        """Clear test data before go-live. Users, menus, screens and fields are kept."""
        from datetime import datetime

        cfg = app.config["PULSE"]
        db = get_db()
        upload_root = app.config["UPLOAD_PATH"]
        backup_dir = backup_dir or "backup_before_golive_%s" % datetime.now().strftime("%Y%m%d_%H%M")
        click.echo("Database: %s on %s" % (cfg["mongo"]["db_name"], cfg["mongo"]["uri"]))
        click.echo("Uploads:  %s" % upload_root)
        click.echo("WILL DELETE (test data):")
        for name in RESET_COLLECTIONS:
            q = {"layout": {"$ne": True}} if name == "rb_reports" else {}
            click.echo("  %-16s %d" % (name, db[name].count_documents(q)))
        click.echo("  plus every uploaded file (attachments, comment files, ticket report images) and Excel export files")
        if clear_options:
            click.echo("Will also EMPTY the value lists of every dropdown, radio and multi-select field.")
        click.echo("KEPT (structure and people):")
        kept = (("users", {}), ("menus", {}), ("screens", {}), ("settings", {}), ("bulk_templates", {}),
                ("tr_templates", {}), ("rb_reports", {"layout": True}))
        for name, q in kept:
            label = "report layout" if name == "rb_reports" else name
            click.echo("  %-16s %d" % (label, db[name].count_documents(q)))
        click.echo("  (fields, tabs, field roles%s, permissions, tool access, email and report "
                   "templates)" % ("" if clear_options else ", dropdown values"))
        click.echo("Backup:   %s" % backup_dir)
        if dry_run:
            click.echo("Dry run: nothing deleted.")
            return
        if not yes and not click.confirm("Continue?", default=False):
            click.echo("Cancelled; nothing deleted.")
            return
        counts = reset_for_golive(db, upload_root, clear_options, backup_dir,
                                  app.config.get("EXPORT_PATH", ""))
        for name, n in counts.items():
            click.echo("  %-22s %d" % (name, n))
        click.echo("Done. Record numbers restart at 001.")
