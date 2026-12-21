"""Portal Management › System (Super Admin): one place to see that Pulse is fine.

health() runs the readiness checks (pulse/readiness.py, the same as `flask check-ready`) plus the
systemd service states, and keeps a summary in settings {_id: "system_health"} so the side bar
can show a red dot when a check failed. capacity() reads disks, MongoDB and the server; volumes()
counts the data Pulse handles; growth() estimates when the backup disk is full.
Everything here only reads; nothing on the server is changed.
"""
import os
import shutil
import subprocess
from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional

from . import timefmt
from .util import utcnow

SETTINGS_ID = "system_health"
SERVICES = ("mongod", "pulse", "pulse-worker", "pulse-backup")
AREA_ORDER = [("Services", "Services"), ("Backup", "Backups"), ("Database", "Database"), ("Storage", "Storage"),
              ("Email", "Email"), ("App", "App settings")]


# ------------------------------------------------------------------ checks
def service_checks() -> List[Dict]:
    """systemd state of the four services; empty where systemd is not available."""
    tool = shutil.which("systemctl")
    if not tool:
        return []
    out = []
    for svc in SERVICES:
        try:
            active = subprocess.run([tool, "is-active", svc], capture_output=True, text=True, timeout=5).stdout.strip()
            enabled = subprocess.run([tool, "is-enabled", svc], capture_output=True, text=True,
                                     timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
        if active == "active" and enabled == "enabled":
            st, detail = "PASS", "running, starts at boot"
        elif active == "active":
            st, detail = "WARN", "running, but not started at boot: systemctl enable %s" % svc
        elif enabled in ("", "not-found"):
            st, detail = "FAIL", "not installed (deploy/%s.service)" % svc
        else:
            st, detail = "FAIL", "%s: systemctl enable --now %s" % (active, svc)
        out.append({"area": "Services", "name": "Service %s" % svc, "status": st, "detail": detail})
    return out


def health(app, db) -> Dict:
    from .readiness import checks, summary

    results = service_checks() + checks(app)
    s = summary(results)
    by_area = []
    for key, label in AREA_ORDER:
        items = [r for r in results if r["area"] == key]
        if items:
            st = "FAIL" if any(r["status"] == "FAIL" for r in items) else (
                "WARN" if any(r["status"] == "WARN" for r in items) else "PASS")
            by_area.append({"key": key, "label": label, "checks": items, "status": st,
                            "passed": sum(r["status"] == "PASS" for r in items)})
    if s["FAIL"]:
        word = "Needs action: %d check%s failed" % (s["FAIL"], "" if s["FAIL"] == 1 else "s")
    elif s["WARN"]:
        word = "Healthy, %d thing%s to look at" % (s["WARN"], "" if s["WARN"] == 1 else "s")
    else:
        word = "Healthy"
    at = utcnow()
    db.settings.update_one({"_id": SETTINGS_ID}, {"$set": {"at": at, "pass": s["PASS"], "warn": s["WARN"],
                                                           "fail": s["FAIL"]}}, upsert=True)
    return {"results": results, "areas": by_area, "summary": s, "word": word, "at": at,
            "needs": [r for r in results if r["status"] != "PASS"]}


def last_failed(db) -> bool:
    """For the side bar: did the last health check find a failure?"""
    doc = db.settings.find_one({"_id": SETTINGS_ID}, {"fail": 1}) or {}
    return bool(doc.get("fail"))


# ------------------------------------------------------------------ capacity
def _disk(path: str) -> Optional[Dict]:
    probe = path
    while probe and not os.path.exists(probe):
        probe = os.path.dirname(probe)
    try:
        du = shutil.disk_usage(probe or "/")
    except OSError:
        return None
    return {"path": path, "total": du.total, "used": du.used, "free": du.free,
            "used_ratio": du.used / du.total if du.total else 0, "free_ratio": du.free / du.total if du.total else 0}


def _memory() -> Optional[Dict]:
    try:
        with open("/proc/meminfo") as fh:
            info = {ln.split(":")[0]: int(ln.split()[1]) * 1024 for ln in fh if ln.split()[1:2]}
    except (OSError, ValueError, IndexError):
        return None
    total, avail = info.get("MemTotal"), info.get("MemAvailable")
    if not total or avail is None:
        return None
    return {"total": total, "used": total - avail, "used_ratio": (total - avail) / total}


def capacity(app, db) -> Dict:
    from . import backup as bk

    app_disk = _disk(app.config["UPLOAD_PATH"])
    backup_disk = _disk(bk.root_of(app.config["PULSE"]))
    same = bool(app_disk and backup_disk and os.path.exists(app.config["UPLOAD_PATH"])
                and os.path.exists(bk.root_of(app.config["PULSE"]))
                and os.stat(app.config["UPLOAD_PATH"]).st_dev == os.stat(bk.root_of(app.config["PULSE"])).st_dev)
    mongo = None
    try:
        st = db.command("dbStats")
        mongo = {"data": st.get("dataSize"), "storage": st.get("storageSize"), "indexes": st.get("indexSize"),
                 "collections": st.get("collections")}
    except Exception:
        mongo = None
    try:
        load = os.getloadavg()
    except OSError:
        load = None
    cpus = os.cpu_count() or 1
    return {"app_disk": app_disk, "backup_disk": backup_disk, "same_disk": same, "mongo": mongo,
            "cpus": cpus, "load": load, "load_ratio": min(1.0, load[0] / cpus) if load else None,
            "memory": _memory()}


# ------------------------------------------------------------------ data volumes
def _month_start(d: date) -> datetime:
    return timefmt.local_day_start_utc(datetime.combine(d.replace(day=1), time.min))


def volumes(app, db) -> Dict:
    from . import backup as bk

    today = timefmt.now_local().date()
    first = today.replace(day=1)
    months = []
    start = first
    for _ in range(6):
        months.append(start)
        start = (start - timedelta(days=1)).replace(day=1)
    months.reverse()
    per_month = []
    for i, m in enumerate(months):
        until = _month_start(months[i + 1]) if i + 1 < len(months) else utcnow()
        per_month.append({"label": m.strftime("%b"), "year": m.year,
                          "count": db.records.count_documents({"created_at": {"$gte": _month_start(m), "$lt": until}})})
    docs = None
    found = bk.backups(bk.root_of(app.config["PULSE"])) if os.path.isdir(bk.root_of(app.config["PULSE"])) else []
    if found and (found[0].get("files") or {}).get("total") is not None:
        f = found[0]["files"]
        docs = {"count": f["total"], "bytes": f.get("bytes_total"), "source": "latest backup %s" % found[0]["rel"]}
    else:
        agg = list(db.attachments.aggregate([{"$group": {"_id": None, "n": {"$sum": 1}, "b": {"$sum": "$size"}}}]))
        docs = {"count": agg[0]["n"] if agg else 0, "bytes": agg[0]["b"] if agg else 0, "source": "ticket attachments"}
    return {"tickets": db.records.estimated_document_count(),
            "this_month": per_month[-1]["count"],
            "open": db.records.count_documents({"sgroup": {"$nin": ["closed", "cancelled"]}}),
            "documents": docs, "audit": db.audit.estimated_document_count(),
            "notifications": db.notifications.estimated_document_count(),
            "exports": db.exports.estimated_document_count(), "users": db.users.count_documents({"active": True}),
            "per_month": per_month, "max_month": max([m["count"] for m in per_month] + [1])}


def growth(app, db, cap: Dict) -> Dict:
    """Backup disk use per day over the last 30 days of backups, and when the disk is full."""
    since = utcnow() - timedelta(days=30)
    runs = list(db.backup_runs.find({"started_at": {"$gte": since}, "status": {"$in": ["ok", "warning"]},
                                     "manual": {"$ne": True}}, {"size_new": 1, "started_at": 1}))
    disk = cap.get("backup_disk")
    if len(runs) < 3 or not disk:
        return {"enough": False, "runs": len(runs)}
    first = min(r["started_at"] for r in runs)
    days = max(1.0, (utcnow() - (first if first.tzinfo else first.replace(tzinfo=utcnow().tzinfo))).total_seconds() / 86400)
    per_day = sum(int(r.get("size_new") or 0) for r in runs) / days
    if per_day <= 0:
        return {"enough": True, "per_month": 0, "months_left": None}
    usable = disk["free"] - disk["total"] * 0.20          # Pulse warns at 20% free
    return {"enough": True, "per_month": per_day * 30, "months_left": max(0.0, usable / (per_day * 30))}


# ------------------------------------------------------------------ PDF report
def report_pdf(h: Dict, cap: Dict, vol: Dict, app_name: str, human) -> bytes:
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(True, margin=14)
    from .reports import FONT_DIR

    family = "Helvetica"
    if os.path.isfile(os.path.join(FONT_DIR, "Inter-Regular.ttf")):
        pdf.add_font("Body", "", os.path.join(FONT_DIR, "Inter-Regular.ttf"))
        family = "Body"
    pdf.add_page()

    def txt(s):
        s = str(s)
        return s if family != "Helvetica" else s.encode("latin-1", "replace").decode("latin-1")

    pdf.set_font(family, size=16)
    pdf.cell(0, 9, txt("%s system health" % app_name), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(family, size=9)
    pdf.set_text_color(90, 100, 120)
    pdf.cell(0, 5, txt("Checked %s · %s" % (timefmt.fmt(h["at"], "%d %b %Y %I:%M %p"), h["word"])),
             new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 5, txt("%(PASS)d passed · %(WARN)d warnings · %(FAIL)d failed" % h["summary"]),
             new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
    colours = {"PASS": (14, 138, 95), "WARN": (183, 121, 31), "FAIL": (200, 23, 77)}
    for area in h["areas"]:
        pdf.set_text_color(13, 37, 61)
        pdf.set_font(family, size=11)
        pdf.cell(0, 7, txt(area["label"]), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(family, size=8.5)
        for r in area["checks"]:
            pdf.set_text_color(*colours[r["status"]])
            pdf.cell(14, 5, r["status"])
            pdf.set_text_color(13, 37, 61)
            pdf.cell(62, 5, txt(r["name"])[:48])
            pdf.set_text_color(90, 100, 120)
            pdf.multi_cell(0, 5, txt(r["detail"]), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1)
    pdf.set_text_color(13, 37, 61)
    pdf.set_font(family, size=11)
    pdf.cell(0, 7, "Capacity and data", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(family, size=8.5)
    lines = []
    for label, d in (("App disk", cap.get("app_disk")), ("Backup disk", cap.get("backup_disk"))):
        if d:
            lines.append("%s: %s free of %s (%s)" % (label, human(d["free"]), human(d["total"]), d["path"]))
    if cap.get("mongo"):
        lines.append("MongoDB: data %s · indexes %s" % (human(cap["mongo"]["data"]), human(cap["mongo"]["indexes"])))
    lines.append("Tickets: %s in total · %s this month · %s open" % (
        "{:,}".format(vol["tickets"]), "{:,}".format(vol["this_month"]), "{:,}".format(vol["open"])))
    lines.append("Documents: %s · %s" % ("{:,}".format(vol["documents"]["count"]), human(vol["documents"]["bytes"])))
    lines.append("Audit entries: %s · active users: %s" % ("{:,}".format(vol["audit"]), vol["users"]))
    for ln in lines:
        pdf.multi_cell(0, 5, txt(ln), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
