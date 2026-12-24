"""`flask check-ready`: is this server ready for production and able to recover?

Each check gives PASS, WARN (works, but needs attention) or FAIL (must be fixed). Nothing is
changed, except that --deep re-reads the newest backup to check its checksums.
scripts/check_ready.sh runs this as the pulse user and adds the systemd and port checks.
"""
import importlib
import os
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from typing import Dict, List, Tuple

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


def _writable(path: str) -> Tuple[bool, str]:
    if not os.path.isdir(path):
        return False, "does not exist"
    try:
        fd, tmp = tempfile.mkstemp(dir=path, prefix=".pulse-check-")
        os.close(fd)
        os.unlink(tmp)
        return True, ""
    except OSError as exc:
        return False, "not writable (%s)" % exc.strerror


def _links_work(folder: str) -> bool:
    """Snapshots hard-link unchanged documents to the previous backup in the same folder."""
    try:
        fd, a = tempfile.mkstemp(dir=folder, prefix=".pulse-link-")
        os.close(fd)
        b = a + ".2"
        try:
            os.link(a, b)
            os.unlink(b)
            return True
        except OSError:
            return False
        finally:
            os.unlink(a)
    except OSError:
        return False


def _age_hours(dt) -> float:
    if dt is None:
        return 1e9
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - dt).total_seconds() / 3600


def checks(app, deep: bool = False) -> List[Dict]:
    """[{area, name, status, detail}] in the order they are shown."""
    from . import backup as bk
    from . import mailer
    from .db import get_db
    from .rbac import SUPER_ADMIN

    cfg = app.config["PULSE"]
    out = []

    def add(area, name, status, detail=""):
        out.append({"area": area, "name": name, "status": status, "detail": detail})

    # ---------------- application
    A = "App"
    add(A, "Python version", PASS if sys.version_info >= (3, 9) else FAIL, sys.version.split()[0])
    missing = []
    for mod in ("flask", "pymongo", "openpyxl", "fpdf", "docx", "lxml", "yaml", "gunicorn"):
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append(mod)
    add(A, "Python packages", FAIL if missing else PASS,
        ("missing: %s (run pip install -r requirements.txt)" % ", ".join(missing)) if missing else "all installed")
    conf = app.config.get("PULSE_CONFIG_PATH", "")
    if os.path.isfile(conf):
        mode = stat.S_IMODE(os.stat(conf).st_mode)
        add(A, "config.yaml", WARN if mode & 0o007 else PASS,
            "%s%s" % (conf, " is readable by everyone: chmod 640" if mode & 0o007 else ""))
    else:
        add(A, "config.yaml", FAIL, "not found at %s" % conf)
    secret = (cfg.get("app") or {}).get("secret_key")
    add(A, "Secret key", FAIL if not secret or secret == "change-me" or len(str(secret)) < 32 else PASS,
        "set" if secret and secret != "change-me" else "not set: sessions end on every restart")
    add(A, "Debug mode", FAIL if (cfg.get("app") or {}).get("debug") else PASS,
        "on: switch off in production" if (cfg.get("app") or {}).get("debug") else "off")

    D = "Database"
    try:
        db = get_db()
        if not cfg["mongo"]["uri"].startswith("mongomock://"):
            db.client.admin.command("ping")
        add(D, "MongoDB reachable", PASS, "%s on %s" % (db.name, cfg["mongo"]["uri"].split("@")[-1]))
    except Exception as exc:
        add(D, "MongoDB reachable", FAIL, str(exc)[:200])
        return out
    admins = db.users.count_documents({"role": SUPER_ADMIN, "active": True})
    add(D, "Super Admin", PASS if admins else FAIL, "%d active" % admins)
    pending = db.users.count_documents({"role": SUPER_ADMIN, "active": True, "must_change_password": True})
    if pending:
        add(D, "Super Admin password", WARN, "%d still on the first-time password" % pending)
    add(D, "Ticket types", PASS if db.menus.count_documents({"parent_id": None}) else WARN,
        "%d parent menus, %d screens, %d tickets" % (db.menus.count_documents({"parent_id": None}),
                                                    db.screens.count_documents({}),
                                                    db.records.estimated_document_count()))
    unindexed = db.records.count_documents({"sgroup": {"$exists": False}})
    add(D, "Search index", WARN if unindexed else PASS,
        ("%d tickets not indexed: run flask reindex-records" % unindexed) if unindexed else "up to date")

    F = "Storage"
    for label, path in (("Upload folder", app.config["UPLOAD_PATH"]), ("Export folder", app.config["EXPORT_PATH"])):
        if not os.path.exists(path) and _writable(os.path.dirname(path))[0]:
            add(F, label, PASS, path + " (created on first use)")
            continue
        ok, why = _writable(path)
        add(F, label, PASS if ok else FAIL, path + ("" if ok else ": " + why))

    M = "Email"
    mail = cfg.get("mail") or {}
    add(M, "Mail server", PASS if mailer.enabled(cfg) else WARN,
        ("%s:%s from %s" % (mail.get("host"), mail.get("port"), mail.get("from_address"))) if mailer.enabled(cfg)
        else "not set up: backup results and reports are not emailed")
    add(M, "Portal address in emails", PASS if mail.get("base_url") else WARN,
        mail.get("base_url") or "mail.base_url is empty: links in emails won't open the portal")

    W = "Services"
    from .jobs import HEARTBEAT_ID, worker_alive

    beat = (db.settings.find_one({"_id": HEARTBEAT_ID}) or {}).get("at")
    add(W, "pulse-worker (exports, daily report)", PASS if worker_alive(db) else FAIL,
        "heartbeat %s" % ("never" if beat is None else "%.0f min ago" % (_age_hours(beat) * 60)))
    beat = (db.settings.find_one({"_id": bk.BEAT_ID}) or {}).get("beat")
    add(W, "pulse-backup (nightly backups)", PASS if bk.worker_alive(db) else FAIL,
        "heartbeat %s" % ("never" if beat is None else "%.0f min ago" % (_age_hours(beat) * 60)))

    # ---------------- backup and recovery
    B = "Backup"
    root = bk.root_of(cfg)
    bcfg = bk.settings(db)
    ok, why = _writable(root)
    add(B, "Backup folder", PASS if ok else FAIL, root + ("" if ok else ": " + why))
    if root.startswith(("/root", "/opt/pulse")):
        add(B, "Backup folder location", WARN, "inside %s: keep backups apart from the app" % root.split("/")[1])
    if ok:
        add(B, "Hard links in backup folder", PASS if _links_work(root) else WARN,
            "unchanged documents share space between backups" if _links_work(root)
            else "not supported on this file system: every backup copies all documents again")
    dump, rest = bk._mongo_tool(cfg, "mongodump"), bk._mongo_tool(cfg, "mongorestore")
    add(B, "mongodump / mongorestore", PASS if dump and rest else WARN,
        "%s, %s" % (dump, rest) if dump and rest else "not installed: JSON copies are made instead (slower); "
                                                     "install mongodb-database-tools")
    du = bk.disk(root)
    if du:
        add(B, "Free disk", FAIL if du["free_ratio"] < 0.10 else (WARN if du["low"] else PASS),
            "%s free of %s (%d%%)" % (bk.human(du["free"]), bk.human(du["total"]), du["free_ratio"] * 100))
    add(B, "Nightly schedule", PASS if bcfg.get("enabled") else FAIL,
        ("on at %s %s" % (bcfg["run_at"], "GST")) if bcfg.get("enabled") else "switched off in Backups › Status")
    to = bk.recipients(db, bcfg)
    add(B, "Backup email list", PASS if to else WARN, "%d address(es)" % len(to) if to else "nobody chosen")
    if bcfg.get("copy_to"):
        exists = os.path.isdir(bcfg["copy_to"])
        add(B, "Off-server copy", PASS if exists and shutil.which("rsync") else FAIL,
            bcfg["copy_to"] + ("" if exists else " is not mounted") + ("" if shutil.which("rsync") else "; rsync missing"))
    else:
        add(B, "Off-server copy", WARN, "off: a lost disk loses the backups too")
    found = bk.backups(root) if os.path.isdir(root) else []
    last = db.backup_runs.find_one({"status": {"$ne": "running"}}, sort=[("started_at", -1)])
    if not found:
        add(B, "Latest backup", FAIL, "none yet: press Back up now, or run flask backup run")
    else:
        newest = found[0]
        try:
            age = _age_hours(datetime.fromisoformat(newest["started_at"]))
        except (KeyError, ValueError):
            age = 1e9
        add(B, "Latest backup", PASS if age < 26 else FAIL,
            "%s, %.0f h ago%s" % (newest["rel"], age, "" if age < 26 else (
                ": nightly backups are not running" if bcfg.get("enabled") else ": nightly backups are switched off")))
        if last and last.get("status") == "failed":
            add(B, "Last run", FAIL, "failed: %s" % last.get("error", ""))
        elif last and last.get("status") == "warning":
            add(B, "Last run", WARN, "; ".join(last.get("warnings") or []))
        if deep:
            good, problems = bk.verify(newest["path"])
            add(B, "Checksums of latest", PASS if good else FAIL, "all match" if good else "; ".join(problems[:3]))
        else:
            add(B, "Checksums of latest", PASS if newest.get("verified") else WARN,
                "matched when made" if newest.get("verified") else "not checked: run with --deep")
        with_db = [m for m in found if not m.get("database_removed")]
        add(B, "Database copy to restore from", PASS if with_db else FAIL,
            with_db[0]["rel"] if with_db else "no backup holds a database copy")
        add(B, "Weekly / monthly", PASS if any(m["kind"] != "daily" for m in found) else WARN,
            "%d weekly, %d monthly" % (sum(m["kind"] == "weekly" for m in found),
                                       sum(m["kind"] == "monthly" for m in found)))
    test = bk.state(db).get("restore_test")
    if test:
        add(B, "Restore test", PASS if test.get("ok") else FAIL,
            "%s: %s of %s tickets" % (test.get("backup"), test.get("found", "-"), test.get("expected")))
    else:
        add(B, "Restore test", WARN, "not run yet (Sundays): run flask backup restore-test")
    script = os.path.join(os.path.dirname(app.root_path), "scripts", "restore.sh")
    add(B, "Restore script", PASS if os.path.isfile(script) else FAIL, script)
    return out


def summary(results: List[Dict]) -> Dict[str, int]:
    return {s: sum(r["status"] == s for r in results) for s in (PASS, WARN, FAIL)}


def register(app) -> None:
    import click

    @app.cli.command("check-ready")
    @click.option("--deep", is_flag=True, help="Also re-check every checksum of the newest backup.")
    def check_ready(deep):
        """Check that the app, its services and backups are ready for production."""
        results = checks(app, deep=deep)
        colour = {PASS: "green", WARN: "yellow", FAIL: "red"}
        area = None
        for r in results:
            if r["area"] != area:
                area = r["area"]
                click.echo("\n" + click.style(area, bold=True))
            click.echo("  %s  %-36s %s" % (click.style(r["status"], fg=colour[r["status"]]), r["name"], r["detail"]))
        s = summary(results)
        from .db import get_db
        from .util import utcnow

        get_db().settings.update_one({"_id": "system_health"}, {"$set": {"at": utcnow(), "pass": s[PASS],
                                                                        "warn": s[WARN], "fail": s[FAIL]}},
                                     upsert=True)
        click.echo("\n%d passed, %d warnings, %d failed" % (s[PASS], s[WARN], s[FAIL]))
        if s[FAIL]:
            click.echo("NOT READY: fix every FAIL above.")
            raise SystemExit(1)
        click.echo("READY%s." % (" (look at the warnings)" if s[WARN] else ""))
