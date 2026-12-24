"""Portal Management › Backups (Super Admin only): Status, History, Folders, Recovery, Settings.

Read-only views of the backup folder. "Back up now" and "Verify latest" are requests picked up
by the pulse-backup service; restoring is never done from the browser (see Recovery).
"""
import os

from bson import ObjectId
from bson.errors import InvalidId
from flask import abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user

from .. import backup as bk
from .. import mailer
from ..db import get_db
from ..rbac import SUPER_ADMIN, role_required
from . import bp

CASES = [("B", "Database damaged (case B)"), ("A", "App lost (case A)"), ("C", "Rebuild from Excel (case C)")]


def _cfg():
    return current_app.config["PULSE"]


def _root():
    return bk.root_of(_cfg())


@bp.route("/backups")
@role_required(SUPER_ADMIN)
def backups():
    ov = bk.overview(get_db(), _cfg())
    return render_template("admin/backup_status.html", ov=ov, human=bk.human, labels=bk.KIND_LABELS,
                           mail_on=mailer.enabled(_cfg()), page_title="Backups")


@bp.route("/backups/now", methods=["POST"])
@role_required(SUPER_ADMIN)
def backup_now():
    db = get_db()
    action = "verify" if request.form.get("action") == "verify" else "run"
    bk.request(db, action, current_user.username)
    if bk.worker_alive(db):
        flash("Asked the backup service to %s. Refresh in a minute to see the result."
              % ("check the newest backup" if action == "verify" else "make a backup now"), "success")
    else:
        flash("The pulse-backup service is not running, so nothing will happen until it starts. On the server run: "
              "systemctl start pulse-backup (or flask --app wsgi backup run).", "error")
    return redirect(url_for("admin.backups"))


@bp.route("/backups/switch", methods=["POST"])
@role_required(SUPER_ADMIN)
def backup_switch():
    from .. import sysinfo

    value = request.form.get("on")
    if value not in ("0", "1"):
        abort(400)
    db = get_db()
    bk.set_enabled(db, _cfg(), value == "1", current_user.username)
    if value == "1":
        due = bk.overview(db, _cfg())["next_due"]
        flash("Automatic backups are on. %s" % ("Today's backup has not run yet, so it starts now."
                                                if due else "The next one runs at the usual time."), "success")
    else:
        flash("Automatic backups are off. No daily, weekly or monthly backup is made until you switch them on again.",
              "info")
    try:  # the red dot in the side bar: no nightly run refreshes it while backups are off
        sysinfo.health(current_app, db)
    except Exception:
        current_app.logger.exception("System health check after the backup switch failed")
    return redirect(url_for("admin.backups"))


@bp.route("/backups/history")
@role_required(SUPER_ADMIN)
def backup_history():
    from .. import reports_hub as hub
    from ..paging import page_args

    a = request.args
    d_from, d_to, since, until, err = hub.date_range(a.get("from", ""), a.get("to", ""))
    if err:
        flash(err, "info")
    kind = a.get("kind", "") if a.get("kind", "") in bk.KINDS else ""
    page, per_page = page_args(25)
    rows, total = bk.runs(get_db(), kind, since, until, (page - 1) * per_page, per_page)
    return render_template("admin/backup_history.html", rows=rows, total=total, page=page, page_size=per_page,
                           f={"from": d_from.isoformat(), "to": d_to.isoformat(), "kind": kind},
                           kinds=sorted(bk.KIND_LABELS.items(), key=lambda kv: kv[1]), human=bk.human,
                           labels=bk.KIND_LABELS, page_title="Backup history")


@bp.route("/backups/history/<run_id>")
@role_required(SUPER_ADMIN)
def backup_run(run_id):
    try:
        run = get_db().backup_runs.find_one({"_id": ObjectId(run_id)})
    except InvalidId:
        run = None
    if run is None:
        abort(404)
    return render_template("admin/backup_run.html", run=run, human=bk.human, labels=bk.KIND_LABELS,
                           page_title="Backup %s %s" % (bk.KIND_LABELS[run["kind"]], run["name"]))


@bp.route("/backups/folders")
@role_required(SUPER_ADMIN)
def backup_folders():
    root = _root()
    listing = None
    if os.path.isdir(root):
        try:
            listing = bk.listing(root, request.args.get("path", ""))
        except bk.BackupError as exc:
            flash(str(exc), "error")
            return redirect(url_for("admin.backup_folders"))
    return render_template("admin/backup_folders.html", root=root, ls=listing, human=bk.human,
                           page_title="Backup folders")


@bp.route("/backups/download")
@role_required(SUPER_ADMIN)
def backup_download():
    root = _root()
    rel = request.args.get("path", "")
    try:
        full = bk.safe_path(root, rel)
    except bk.BackupError:
        abort(404)
    name = os.path.basename(full)
    rel_norm = "/" + os.path.relpath(full, os.path.realpath(root)) + "/"
    if (not os.path.isfile(full) or not name.endswith(bk.DOWNLOADABLE) or "/app/" in rel_norm
            or rel_norm.startswith("/pre-restore/")):
        abort(404)
    return send_file(full, as_attachment=True, download_name=name)


@bp.route("/backups/recovery")
@role_required(SUPER_ADMIN)
def backup_recovery():
    ov = bk.overview(get_db(), _cfg())
    found = ov["all"]
    pick = request.args.get("backup") or (found[0]["rel"] if found else "")
    chosen = next((m for m in found if m["rel"] == pick), found[0] if found else None)
    case = request.args.get("case", "B") if request.args.get("case") in ("A", "B", "C") else "B"
    app_dir = os.path.dirname(current_app.root_path)
    started = None
    if chosen:
        from datetime import datetime

        try:
            started = datetime.fromisoformat(chosen.get("started_at", ""))
        except ValueError:
            started = None
    return render_template("admin/backup_recovery.html", ov=ov, found=found, chosen=chosen, case=case, started=started,
                           cases=CASES, app_dir=app_dir, labels=bk.KIND_LABELS, human=bk.human,
                           page_title="Recovery")


@bp.route("/backups/settings", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def backup_settings():
    db = get_db()
    if request.method == "POST":
        try:
            bk.save_settings(db, request.form, current_user.username, _root())
            flash("Backup settings saved.", "success")
            return redirect(url_for("admin.backup_settings"))
        except bk.BackupError as exc:
            flash(str(exc), "error")
    people = [{"username": u["username"], "name": u.get("display_name") or u["username"], "email": u["email"]}
              for u in db.users.find({"active": True, "email": {"$nin": [None, ""]}}).sort("display_name", 1)]
    people.sort(key=lambda p: p["name"].lower())
    return render_template("admin/backup_settings.html", cfg=bk.settings(db), people=people, root=_root(),
                           mail_on=mailer.enabled(_cfg()), page_title="Backup settings")


# ---------------- System health (option A: one-page board) ----------------

@bp.route("/system")
@role_required(SUPER_ADMIN)
def system_health():
    from .. import sysinfo

    db = get_db()
    h = sysinfo.health(current_app, db)
    cap = sysinfo.capacity(current_app, db)
    vol = sysinfo.volumes(current_app, db)
    return render_template("admin/system_health.html", h=h, cap=cap, vol=vol, grow=sysinfo.growth(current_app, db, cap),
                           human=bk.human, page_title="System health")


@bp.route("/system/report.pdf")
@role_required(SUPER_ADMIN)
def system_report():
    from flask import Response

    from .. import sysinfo, timefmt

    db = get_db()
    h = sysinfo.health(current_app, db)
    data = sysinfo.report_pdf(h, sysinfo.capacity(current_app, db), sysinfo.volumes(current_app, db),
                              _cfg()["app"]["name"], bk.human)
    name = "pulse-system-health-%s.pdf" % timefmt.now_local().strftime("%Y-%m-%d_%H%M")
    return Response(data, mimetype="application/pdf",
                    headers={"Content-Disposition": "attachment; filename=%s" % name})


# ---------------- Beta mode (marks a test server so it is never mistaken for production) ----------------

@bp.route("/system/beta", methods=["GET", "POST"])
@role_required(SUPER_ADMIN)
def beta_mode():
    from .. import environment as env

    db = get_db()
    if request.method == "POST":
        cfg = env.save(db, request.form.get("beta") == "1", request.form.get("label"),
                       request.form.get("colour"), current_user.username)
        if cfg["beta"]:
            flash("Beta mode is on. Every page now shows the %s badge and a %s side bar."
                  % (cfg["label"], env.COLOURS[cfg["colour"]][0].split(" ")[0].lower()), "success")
        else:
            flash("Beta mode is off. The portal looks like production again.", "success")
        return redirect(url_for("admin.beta_mode"))
    return render_template("admin/beta_mode.html", cfg=env.get(db), colours=env.COLOURS,
                           max_label=env.MAX_LABEL, page_title="Beta mode")
