"""`flask backup …` commands: the nightly service, manual runs, checks and recovery.

    flask backup worker                       the pulse-backup service (deploy/pulse-backup.service)
    flask backup run                          back up now (Excel covers today so far)
    flask backup run --night 2026-12-20       the backups due at 00:00 that night
    flask backup run --night … --kind weekly  only one kind for that night
    flask backup verify [BACKUP]              check checksums (newest backup when none given)
    flask backup list                         every backup on disk
    flask backup restore BACKUP [--files-only|--structure-only] [--dry-run]
    flask backup import-excel FOLDER [--dry-run]
    flask backup restore-test [BACKUP]        load into <db>_restore_check and compare counts

Restoring is meant to run through scripts/restore.sh, which stops the services first.
"""
import logging
import os
from datetime import date

import click
from flask import Flask

from .db import get_db


def register_backup(app: Flask) -> None:
    from . import backup as bk

    @app.cli.group("backup")
    def group():
        """Nightly backups and disaster recovery."""

    @group.command("worker")
    @click.option("--once", is_flag=True, help="One pass, then exit.")
    def worker_cmd(once):
        """Run the nightly backup service (keep it running: deploy/pulse-backup.service)."""
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
        click.echo("Backup service started; backups go to %s." % bk.root_of(app.config["PULSE"]))
        bk.work(app, once=once)

    @group.command("run")
    @click.option("--night", default="", help="YYYY-MM-DD: make the backups due at 00:00 that night.")
    @click.option("--kind", type=click.Choice(bk.KINDS), default=None, help="With --night: only this kind.")
    @click.option("--no-email", is_flag=True, help="Don't email the result.")
    def run_cmd(night, kind, no_email):
        """Back up now (or the backups of one night)."""
        try:
            if night:
                runs = bk.run_night(app, date.fromisoformat(night), by="cli", kinds=[kind] if kind else None,
                                    send=not no_email)
            else:
                runs = bk.run_manual(app, by="cli", send=not no_email)
        except (bk.BackupError, ValueError) as exc:
            raise click.ClickException(str(exc))
        for r in runs:
            click.echo("%-8s %-20s %-8s %s" % (r["kind"], r["name"], r["status"], r.get("error") or r.get("path", "")))
            for w in r.get("warnings") or []:
                click.echo("         warning: %s" % w)
        click.echo("Email: %s" % (runs[0].get("email") or {}).get("status", "-") if runs else "")
        if any(r["status"] == "failed" for r in runs):
            raise SystemExit(1)

    def _pick(path):
        root = bk.root_of(app.config["PULSE"])
        if path:
            return os.path.abspath(path if os.path.isabs(path) or os.path.exists(path) else os.path.join(root, path))
        found = bk.backups(root)
        if not found:
            raise click.ClickException("No backup found in %s." % root)
        return found[0]["path"]

    @group.command("list")
    def list_cmd():
        """Every backup on disk, newest first."""
        for m in bk.backups(bk.root_of(app.config["PULSE"])):
            click.echo("%-28s %-8s %-30s db:%s tickets:%s" % (m["rel"], "ok" if m.get("verified") else "?",
                                                            m.get("label", ""),
                                                            "removed" if m.get("database_removed") else "yes",
                                                            m.get("tickets_total", "")))

    @group.command("verify")
    @click.argument("path", required=False)
    def verify_cmd(path):
        """Check a backup's checksums (the newest one when no path is given)."""
        path = _pick(path)
        ok, problems = bk.verify(path)
        click.echo("%s: %s" % (path, "all checksums match" if ok else "PROBLEMS"))
        for p in problems:
            click.echo("  " + p)
        if not ok:
            raise SystemExit(1)

    @group.command("restore")
    @click.argument("path")
    @click.option("--files-only", is_flag=True, help="Only bring back documents (case A).")
    @click.option("--structure-only", is_flag=True, help="Only menus, screens, fields, settings, users (case C).")
    @click.option("--dry-run", is_flag=True, help="Check and list the steps; change nothing.")
    @click.option("--force", is_flag=True, help="Restore even when checksums don't match.")
    @click.option("--yes", is_flag=True, help="Don't ask.")
    def restore_cmd(path, files_only, structure_only, dry_run, force, yes):
        """Restore a backup into the database and upload folder in config.yaml."""
        if files_only and structure_only:
            raise click.ClickException("Pick one of --files-only and --structure-only.")
        mode = "files" if files_only else ("structure" if structure_only else "full")
        path = _pick(path)
        cfg = app.config["PULSE"]
        click.echo("Target database: %s · uploads: %s" % (cfg["mongo"]["db_name"], app.config["UPLOAD_PATH"]))
        if not dry_run and not yes:
            name = os.path.basename(path.rstrip("/"))
            if click.prompt("Type the backup name (%s) to restore it" % name, default="") != name:
                click.echo("Cancelled; nothing changed.")
                return
        try:
            bk.restore(get_db(), cfg, app.config["UPLOAD_PATH"], path, mode=mode, dry_run=dry_run, force=force,
                       say=click.echo)
        except bk.BackupError as exc:
            raise click.ClickException(str(exc))
        if not dry_run:
            click.echo("Restore finished.")

    @group.command("import-excel")
    @click.argument("folder")
    @click.option("--dry-run", is_flag=True, help="Only count what would be loaded.")
    def import_cmd(folder, dry_run):
        """Load tickets back from backup Excel files (when no database copy can be used)."""
        if not os.path.isdir(folder):
            raise click.ClickException("No such folder: %s" % folder)
        bk.import_excel(get_db(), folder, dry_run=dry_run, say=click.echo)

    @group.command("restore-test")
    @click.argument("path", required=False)
    def restore_test_cmd(path):
        """Load a backup into a throwaway database and compare ticket counts."""
        res = bk.restore_test(get_db(), app.config["PULSE"], _pick(path))
        click.echo("Restore test %s: %s of %s tickets%s" % ("passed" if res.get("ok") else "FAILED",
                                                          res.get("found", "-"), res.get("expected"),
                                                          (" (%s)" % res["error"]) if res.get("error") else ""))
