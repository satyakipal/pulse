"""Backup and disaster recovery.

Every night at 00:00 GST the pulse-backup service (`flask backup worker`,
deploy/pulse-backup.service) writes a backup into the backup folder (config backup.path,
default /home/pulse-system-backup):

    <root>/daily/2026-12-20/        made 20 Dec 00:00, Excel covers tickets created 19 Dec
    <root>/weekly/2026-W51/         Friday end of day (Sat 00:00): Excel covers Sat to Fri
    <root>/monthly/2026-12/         last day of the month, end of day: Excel covers the month

Each backup holds:
    manifest.json      what is inside, counts, and a SHA-256 checksum of every file below
    database/          a FULL copy of the database (mongodump archive, or JSON when mongodump
                       is not installed)
    structure/         menus, screens (fields, roles, dropdown values), settings, users,
                       counters and templates as JSON: the portal can be rebuilt without a dump
    excel/             one workbook per ticket type with the tickets created in the period;
                       a hidden sheet carries every ticket in full for `flask backup import-excel`
    files/             every uploaded document. Unchanged files are hard links to the previous
                       backup, so only new documents use space (each backup still shows all)
    app/config.yaml    the server's configuration (owner-only permissions)

Weekly and monthly backups made on the same night as a daily one share its database,
structure and config files through hard links. Nothing about the source code is stored.

Keep rules (Portal Management > Backups > Settings): every backup for keep_years (3); the
database copy inside daily backups for db_daily_days (60), so three years fit on the disk.
Runs are recorded in db.backup_runs and in <root>/backup.log; <root>/status.json is the latest
state. After every night (and every manual run) an email goes to the chosen people.
Restoring is done on the server (scripts/restore.sh, `flask backup restore`), never from the
browser.
"""
import glob
import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time as _time
from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

from . import timefmt
from .util import utcnow

log = logging.getLogger(__name__)

SETTINGS_ID = "backup"          # what the Super Admin sets on the screen
STATE_ID = "backup_state"       # run state: last slot, running lock, requests from the screen
BEAT_ID = "backup_worker"       # heartbeat of the pulse-backup service
KINDS = ("daily", "weekly", "monthly")
KIND_LABELS = {"daily": "Daily", "weekly": "Weekly", "monthly": "Monthly"}
DEFAULT_ROOT = "/home/pulse-system-backup"
DEFAULTS = {"enabled": True, "run_at": "00:00", "keep_years": 3, "db_daily_days": 60,
            "recipients": [], "extra": [], "copy_to": "", "restore_test": True}
STRUCTURE = ("menus", "screens", "settings", "users", "counters", "bulk_templates", "tr_templates")
RUNTIME_SETTINGS = (STATE_ID, BEAT_ID, "export_worker", "system_health", "environment")   # not structure: never restored
LOCK_HOURS = 6
BEAT_STALE = 180                # seconds without a heartbeat = service not running
CHUNK = 30000                   # characters of ticket JSON per Excel cell (limit 32,767)
DATA_SHEET = "_pulse_data"
LOW_DISK = 0.20
NAME_RX = re.compile(r"^(\d{4}-\d{2}-\d{2}(_\d{4})?|\d{4}-W\d{2}(_\d{4})?|\d{4}-\d{2}(_\d{4})?)$")
DOWNLOADABLE = (".xlsx", ".json", ".md", ".log", ".sha256")


class BackupError(RuntimeError):
    pass


# ------------------------------------------------------------------ settings and paths
def root_of(app_cfg: Dict) -> str:
    return os.path.abspath(os.path.expanduser(((app_cfg.get("backup") or {}).get("path") or DEFAULT_ROOT)))


def settings(db) -> Dict:
    doc = db.settings.find_one({"_id": SETTINGS_ID}) or {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in doc.items() if k != "_id"})
    return out


def state(db) -> Dict:
    return db.settings.find_one({"_id": STATE_ID}) or {}


def save_settings(db, form, by: str, root: str) -> Dict:
    from .users import UserError, clean_email

    run_at = (form.get("run_at") or "00:00").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", run_at):
        raise BackupError("Pick a run time like 00:00.")
    try:
        years = int(form.get("keep_years") or 3)
        db_days = int(form.get("db_daily_days") or 60)
    except ValueError:
        raise BackupError("Keep limits must be whole numbers.")
    if not 1 <= years <= 10:
        raise BackupError("Keep backups for 1 to 10 years.")
    if not 7 <= db_days <= years * 366:
        raise BackupError("Keep the daily database copy for at least 7 days and at most as long as the backups.")
    extra = []
    for part in re.split(r"[,;\s]+", form.get("extra") or ""):
        if part:
            try:
                extra.append(clean_email(part))
            except UserError as exc:
                raise BackupError(str(exc))
    copy_to = (form.get("copy_to") or "").strip()
    if copy_to:
        copy_to = os.path.abspath(copy_to)
        if copy_to in ("/", root) or copy_to.startswith(root + os.sep) or root.startswith(copy_to + os.sep):
            raise BackupError("The off-server copy must be a different folder, outside the backup folder "
                              "(for example a network share mounted at /mnt/dr-share/pulse).")
    doc = {"run_at": run_at, "keep_years": years, "db_daily_days": db_days,
           "recipients": sorted(set(form.getlist("recipients"))), "extra": list(dict.fromkeys(extra)),
           "copy_to": copy_to, "restore_test": form.get("restore_test") == "1", "by": by, "saved_at": utcnow()}
    db.settings.update_one({"_id": SETTINGS_ID}, {"$set": doc}, upsert=True)
    return settings(db)


def set_enabled(db, app_cfg: Dict, on: bool, by: str) -> Dict:
    """The on/off switch on Backups > Status. Off stops the nightly daily, weekly and monthly backups;
    Back up now, verify and restore keep working, and existing backups stay."""
    if on != bool(settings(db).get("enabled")):
        db.settings.update_one({"_id": SETTINGS_ID},
                               {"$set": {"enabled": on, "enabled_by": by, "enabled_at": utcnow()}}, upsert=True)
        write_status(db, app_cfg)
    return settings(db)


def recipients(db, cfg: Dict) -> List[str]:
    emails = [u["email"] for u in db.users.find({"username": {"$in": cfg.get("recipients") or []}, "active": True},
                                                {"email": 1}) if u.get("email")]
    return list(dict.fromkeys(emails + list(cfg.get("extra") or [])))


# ------------------------------------------------------------------ periods
def _utc(d: date) -> datetime:
    return timefmt.local_day_start_utc(datetime.combine(d, time.min))


def _fmt_day(d: date) -> str:
    return "%d %s %d" % (d.day, d.strftime("%b"), d.year)


def period(kind: str, night: date) -> Dict:
    """The backup made at 00:00 on `night`: its folder name and the days its Excel covers."""
    if kind == "daily":
        first = last = night - timedelta(days=1)
        name = night.isoformat()
        label = _fmt_day(first)
    elif kind == "weekly":
        last = night - timedelta(days=(night.weekday() - 4) % 7 or 7)      # the Friday before
        first = last - timedelta(days=6)                                     # Saturday
        iso = last.isocalendar()
        name = "%d-W%02d" % (iso[0], iso[1])
        label = "Sat %s – Fri %s" % (_fmt_day(first), _fmt_day(last))
    elif kind == "monthly":
        last = night.replace(day=1) - timedelta(days=1)
        first = last.replace(day=1)
        name = last.strftime("%Y-%m")
        label = last.strftime("%B %Y")
    else:
        raise BackupError("Unknown backup kind %r" % kind)
    return {"kind": kind, "name": name, "first": first, "last": last, "label": label,
            "since": _utc(first), "until": _utc(last + timedelta(days=1))}


def kinds_for(night: date) -> List[str]:
    """Daily every night; weekly when Friday has just ended; monthly when the month has."""
    out = ["daily"]
    if night.weekday() == 5:
        out.append("weekly")
    if night.day == 1:
        out.append("monthly")
    return out


def manual_period(now_local: datetime) -> Dict:
    """Back up now: a daily-kind backup named after the moment, Excel covers today so far."""
    today = now_local.date()
    return {"kind": "daily", "name": "%s_%s" % (today.isoformat(), now_local.strftime("%H%M")), "first": today,
            "last": today, "label": "%s (so far, manual)" % _fmt_day(today), "since": _utc(today),
            "until": utcnow(), "manual": True}


def next_run(cfg: Dict, now_local: Optional[datetime] = None, last_slot: str = "") -> Optional[datetime]:
    if not cfg.get("enabled"):
        return None
    now_local = now_local or timefmt.now_local()
    hh, mm = (int(x) for x in cfg["run_at"].split(":"))
    at = now_local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if at <= now_local and last_slot == now_local.date().isoformat():
        at += timedelta(days=1)
    elif at <= now_local:
        return now_local
    return at


# ------------------------------------------------------------------ small helpers
def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _dir_size(path: str, new_only: bool = False) -> int:
    """Bytes under path. new_only counts only files with a single link (not shared)."""
    total = 0
    for base, _, files in os.walk(path):
        for f in files:
            try:
                st = os.lstat(os.path.join(base, f))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and (not new_only or st.st_nlink == 1):
                total += st.st_size
    return total


def _link_or_copy(src: str, dst: str) -> bool:
    """Hard link src to dst (no extra space); copy when linking is not possible. True = linked."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.link(src, dst)
        return True
    except OSError:
        shutil.copy2(src, dst)
        return False


def _link_tree(src: str, dst: str) -> None:
    for base, _, files in os.walk(src):
        for f in files:
            s = os.path.join(base, f)
            _link_or_copy(s, os.path.join(dst, os.path.relpath(s, src)))


def human(n: Optional[float]) -> str:
    if n is None:
        return "–"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024
    return "%d B" % n


class RunLog:
    """Lines for the run document, the email and <root>/backup.log."""

    def __init__(self, root: str, tag: str):
        self.root, self.tag, self.lines = root, tag, []

    def __call__(self, text: str) -> None:
        stamp = timefmt.now_local().strftime("%Y-%m-%d %H:%M:%S")
        line = "%s %s [%s] %s" % (stamp, timefmt.label(), self.tag, text)
        self.lines.append(line)
        log.info("backup %s: %s", self.tag, text)
        try:
            with open(os.path.join(self.root, "backup.log"), "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def _trim_log(root: str, keep_days: int = 90) -> None:
    path = os.path.join(root, "backup.log")
    if not os.path.isfile(path) or os.path.getsize(path) < 256 * 1024:
        return
    cutoff = (timefmt.now_local() - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    with open(path, encoding="utf-8", errors="replace") as fh:
        kept = [ln for ln in fh if ln[:10] >= cutoff]
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines(kept)


# ------------------------------------------------------------------ database
def _mongo_tool(app_cfg: Dict, name: str) -> Optional[str]:
    uri = (app_cfg.get("mongo") or {}).get("uri", "")
    if uri.startswith("mongomock://"):
        return None
    configured = (app_cfg.get("backup") or {}).get(name) or ""
    return configured if configured and os.path.isfile(configured) else shutil.which(name)


def _tool_config(app_cfg: Dict) -> str:
    """The connection string goes in a private file, never on the command line (ps shows it)."""
    fd, path = tempfile.mkstemp(prefix="pulse-mongo-", suffix=".yaml")
    with os.fdopen(fd, "w") as fh:
        fh.write("uri: %s\n" % json.dumps(app_cfg["mongo"]["uri"]))
    os.chmod(path, 0o600)
    return path


def dump_database(db, app_cfg: Dict, dest: str, say) -> Dict:
    """Full copy of the database into dest/. mongodump archive when available, else JSON."""
    os.makedirs(dest, exist_ok=True)
    counts = {name: db[name].estimated_document_count() for name in sorted(db.list_collection_names())}
    tool = _mongo_tool(app_cfg, "mongodump")
    if tool:
        path = os.path.join(dest, "%s-db.archive.gz" % db.name)
        conf = _tool_config(app_cfg)
        try:
            res = subprocess.run([tool, "--config", conf, "--db", db.name, "--gzip", "--archive=%s" % path],
                                 capture_output=True, text=True, timeout=4 * 3600)
        finally:
            os.unlink(conf)
        if res.returncode != 0:
            raise BackupError("mongodump failed: %s" % (res.stderr or res.stdout).strip()[-600:])
        say("Database: mongodump archive %s" % human(os.path.getsize(path)))
        return {"method": "mongodump", "file": "database/" + os.path.basename(path), "collections": counts}
    from bson import json_util

    folder = os.path.join(dest, "json")
    os.makedirs(folder, exist_ok=True)
    for name in counts:
        with gzip.open(os.path.join(folder, name + ".jsonl.gz"), "wt", encoding="utf-8") as fh:
            for doc in db[name].find():
                fh.write(json_util.dumps(doc) + "\n")
    say("Database: JSON copy of %d collections (mongodump is not installed)" % len(counts))
    return {"method": "json", "file": "database/json", "collections": counts}


def dump_structure(db, dest: str) -> Dict:
    from bson import json_util

    os.makedirs(dest, exist_ok=True)
    out = {}
    for name in STRUCTURE:
        q = {"_id": {"$nin": list(RUNTIME_SETTINGS)}} if name == "settings" else {}
        docs = list(db[name].find(q))
        with open(os.path.join(dest, name + ".json"), "w", encoding="utf-8") as fh:
            fh.write(json_util.dumps(docs, indent=1))
        out[name] = len(docs)
    return out


def copy_config(src: str, dest: str) -> bool:
    if not os.path.isfile(src):
        return False
    os.makedirs(dest, exist_ok=True)
    os.chmod(dest, 0o700)
    target = os.path.join(dest, "config.yaml")
    shutil.copy2(src, target)
    os.chmod(target, 0o600)
    return True


# ------------------------------------------------------------------ Excel
_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _safe(value):
    if isinstance(value, str):
        value = _BAD.sub("", value)
        return value[:32000]
    return value


def _sheet_name(name: str, taken: set) -> str:
    base = re.sub(r"[\[\]:*?/\\]", " ", name or "Tickets").strip()[:28] or "Tickets"
    out, n = base, 2
    while out.lower() in taken:
        out, n = "%s %d" % (base[:25], n), n + 1
    taken.add(out.lower())
    return out


def _comments_text(record: dict) -> str:
    out = []
    for c in record.get("comments") or []:
        at = timefmt.to_local(c.get("at"))
        line = "%s · %s: %s" % (at.strftime("%d %b %Y %I:%M %p") if at else "", c.get("by", ""), c.get("text", ""))
        if c.get("file"):
            line += " [file: files/%s]" % c["file"].get("path", "")
        out.append(line)
    return "\n".join(out)


def _attachments(screen: dict, record: dict) -> str:
    from .records import file_metas

    paths = []
    for f in screen.get("fields", []):
        if f.get("control") == "file":
            paths += ["files/" + m["path"] for m in file_metas((record.get("data") or {}).get(f["key"]))]
    return "\n".join(paths)


def ticket_workbook(db, screens: List[dict], query: Dict, path: str, title: str) -> int:
    """One workbook for a ticket type: a readable sheet per screen, table rows, and the hidden
    data sheet with every ticket in full. Returns the number of tickets written."""
    from bson import json_util
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font, PatternFill

    from .exports import _cell
    from .records import table_rows
    from .screens import ScreenRepository

    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="533AFD")
    wb = Workbook(write_only=True)
    taken = {DATA_SHEET.lower()}
    tz = timefmt.label()
    table_lines, data_lines, total = [], [], 0

    def head(ws, cols):
        cells = []
        for h in cols:
            c = WriteOnlyCell(ws, value=h)
            c.font, c.fill = head_font, head_fill
            cells.append(c)
        ws.append(cells)

    def local(dt):
        loc = timefmt.to_local(dt)
        return loc.replace(tzinfo=None) if loc else None

    for screen in screens:
        q = dict(query, screen_id=screen["_id"])
        if not db.records.count_documents(q):
            continue
        fields = [f for f in ScreenRepository.fields(screen) if f["control"] != "auto_number"]
        ws = wb.create_sheet(_sheet_name(screen.get("name"), taken))
        ws.freeze_panes = "B2"
        head(ws, ["Ticket no.", "Created (%s)" % tz, "Created by", "Owner", "Updated (%s)" % tz, "Updated by"]
             + [f["label"] for f in fields] + ["Comments", "Attachments"])
        for r in db.records.find(q).sort("created_at", 1):
            data = r.get("data") or {}
            ws.append([_safe(v) for v in
                       [r.get("number", ""), local(r.get("created_at")), r.get("created_by", ""), r.get("owner", ""),
                        local(r.get("updated_at")), r.get("updated_by", "")]
                       + [_cell(f, data.get(f["key"])) for f in fields]
                       + [_comments_text(r), _attachments(screen, r)]])
            for f in fields:
                if f["control"] == "table" and data.get(f["key"]):
                    cols = [c.get("label", c.get("key", "")) for c in f.get("columns", [])]
                    for i, row in enumerate(table_rows(f, data[f["key"]]), start=1):
                        table_lines.append([r.get("number", ""), f["label"], i,
                                            " · ".join("%s: %s" % (c, v) for c, v in zip(cols, row) if v)])
            blob = json_util.dumps(r)
            data_lines.append([str(screen["_id"]), r.get("number", ""),
                               (r.get("updated_at") or r.get("created_at") or utcnow()).isoformat()]
                              + [blob[i:i + CHUNK] for i in range(0, len(blob), CHUNK)])
            total += 1
    if table_lines:
        ws = wb.create_sheet(_sheet_name("Table rows", taken))
        head(ws, ["Ticket no.", "Field", "Row", "Values"])
        for line in table_lines:
            ws.append([_safe(v) for v in line])
    ws = wb.create_sheet(DATA_SHEET)
    ws.sheet_state = "hidden"
    ws.append(["screen_id", "number", "updated_at", "ticket (JSON, continues in the next columns)"])
    for line in data_lines:
        ws.append(line)
    wb.properties.title = title
    wb.save(path)
    return total


def excel_for_period(db, dest: str, since: datetime, until: datetime) -> List[Dict]:
    """One workbook per ticket type (parent menu) with the tickets created in [since, until)."""
    from .bulk_update import screens_of
    from .menus import MenuRepository

    os.makedirs(dest, exist_ok=True)
    out, used = [], set()
    for parent in MenuRepository(db).parents():
        ids = screens_of(db, parent["_id"])
        screens = [s for s in (db.screens.find_one({"_id": i}) for i in ids) if s]
        if not screens:
            continue
        q = {"screen_id": {"$in": [s["_id"] for s in screens]}, "created_at": {"$gte": since, "$lt": until}}
        if not db.records.count_documents(q):
            continue
        base = re.sub(r"[^\w\- ]+", "", parent.get("name") or "Tickets").strip() or "Tickets"
        name, n = base, 2
        while name.lower() in used:
            name, n = "%s %d" % (base, n), n + 1
        used.add(name.lower())
        path = os.path.join(dest, name + ".xlsx")
        count = ticket_workbook(db, screens, {"created_at": q["created_at"]}, path, parent.get("name") or name)
        out.append({"file": "excel/" + name + ".xlsx", "ticket_type": parent.get("name") or name, "tickets": count})
    return out


# ------------------------------------------------------------------ documents
def snapshot_files(upload_root: str, dest: str, previous: Optional[str]) -> Dict:
    """Copy every uploaded document into dest. Files unchanged since the previous backup are hard
    links to it, so they use no space. Returns totals and the checksums of added files."""
    os.makedirs(dest, exist_ok=True)
    total = added = bytes_total = bytes_added = 0
    sums = {}
    if not upload_root or not os.path.isdir(upload_root):
        return {"total": 0, "added": 0, "bytes_total": 0, "bytes_added": 0, "added_sha256": {}}
    for base, dirs, files in os.walk(upload_root):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(base, d))]
        for f in files:
            src = os.path.join(base, f)
            if os.path.islink(src) or not os.path.isfile(src):
                continue
            rel = os.path.relpath(src, upload_root)
            st = os.stat(src)
            target = os.path.join(dest, rel)
            prev = os.path.join(previous, rel) if previous else None
            total += 1
            bytes_total += st.st_size
            if prev and os.path.isfile(prev):
                pst = os.stat(prev)
                if pst.st_size == st.st_size and int(pst.st_mtime) == int(st.st_mtime):
                    if _link_or_copy(prev, target):
                        continue
                    bytes_added += st.st_size
                    continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(src, target)
            sums[rel] = _sha256(target)
            added += 1
            bytes_added += st.st_size
    return {"total": total, "added": added, "bytes_total": bytes_total, "bytes_added": bytes_added,
            "added_sha256": sums}


# ------------------------------------------------------------------ backups on disk
def backups(root: str, kind: Optional[str] = None) -> List[Dict]:
    """Finished backups (with a manifest), newest first."""
    out = []
    for k in ([kind] if kind else KINDS):
        for path in glob.glob(os.path.join(root, k, "*", "manifest.json")):
            try:
                with open(path, encoding="utf-8") as fh:
                    man = json.load(fh)
            except (OSError, ValueError):
                continue
            man["path"] = os.path.dirname(path)
            man["rel"] = os.path.relpath(man["path"], root)
            out.append(man)
    return sorted(out, key=lambda m: m.get("started_at", ""), reverse=True)


def newest_files_dir(root: str) -> Optional[str]:
    for man in backups(root):
        d = os.path.join(man["path"], "files")
        if os.path.isdir(d):
            return d
    return None


def _checksums(folder: str, skip_files: bool = True) -> Dict[str, str]:
    out = {}
    for base, dirs, files in os.walk(folder):
        rel_base = os.path.relpath(base, folder)
        if skip_files and (rel_base == "files" or rel_base.startswith("files" + os.sep)):
            continue
        for f in files:
            rel = os.path.normpath(os.path.join(rel_base, f))
            if rel in ("manifest.json", "files-added.sha256"):
                continue
            out[rel] = _sha256(os.path.join(base, f))
    return out


def verify(path: str) -> Tuple[bool, List[str]]:
    """Check a backup against its manifest: every checksum, the document count and the
    checksums of the documents added by it. Returns (ok, problems)."""
    problems = []
    try:
        with open(os.path.join(path, "manifest.json"), encoding="utf-8") as fh:
            man = json.load(fh)
    except (OSError, ValueError) as exc:
        return False, ["manifest.json can't be read: %s" % exc]
    for rel, want in (man.get("checksums") or {}).items():
        full = os.path.join(path, rel)
        if not os.path.isfile(full):
            problems.append("missing: %s" % rel)
        elif _sha256(full) != want:
            problems.append("checksum differs: %s" % rel)
    files = man.get("files") or {}
    fdir = os.path.join(path, "files")
    if files.get("total"):
        n = sum(len(fs) for _, _, fs in os.walk(fdir)) if os.path.isdir(fdir) else 0
        if n != files["total"]:
            problems.append("documents: %d found, %d expected" % (n, files["total"]))
    sums = os.path.join(path, "files-added.sha256")
    if os.path.isfile(sums):
        with open(sums, encoding="utf-8") as fh:
            for line in fh:
                want, _, rel = line.rstrip("\n").partition("  ")
                full = os.path.join(fdir, rel)
                if not os.path.isfile(full) or _sha256(full) != want:
                    problems.append("document differs or is missing: %s" % rel)
    db_file = (man.get("database") or {}).get("file", "")
    if db_file.endswith(".gz") and os.path.isfile(os.path.join(path, db_file)):
        try:
            with gzip.open(os.path.join(path, db_file), "rb") as fh:
                while fh.read(1 << 20):
                    pass
        except (OSError, EOFError) as exc:
            problems.append("database archive can't be read: %s" % exc)
    return not problems, problems[:50]


def write_manifest(path: str, man: Dict) -> None:
    tmp = os.path.join(path, "manifest.json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(man, fh, indent=1, default=str)
    os.replace(tmp, os.path.join(path, "manifest.json"))


# ------------------------------------------------------------------ one backup
def make_backup(db, app_cfg: Dict, upload_root: str, per: Dict, by: str = "schedule",
                share_from: Optional[str] = None, config_path: str = "") -> Dict:
    """Write one backup for the period `per` (see period()). With share_from (the daily backup
    made the same night), its database, structure and config are hard-linked, not dumped again.
    Returns the run document (also stored in db.backup_runs)."""
    root = root_of(app_cfg)
    os.makedirs(root, exist_ok=True)
    kind, name = per["kind"], per["name"]
    final = os.path.join(root, kind, name)
    if os.path.exists(final):
        name = "%s_%s" % (name, timefmt.now_local().strftime("%H%M%S"))
        final = os.path.join(root, kind, name)
    work = os.path.join(root, kind, ".%s.partial" % name)
    say = RunLog(root, "%s %s" % (kind, name))
    started = utcnow()
    t0 = _time.time()
    doc = {"kind": kind, "name": name, "rel": "%s/%s" % (kind, name), "label": per["label"],
           "since": per["since"], "until": per["until"], "manual": bool(per.get("manual")), "by": by,
           "started_at": started, "status": "running", "warnings": [], "error": ""}
    doc["_id"] = db.backup_runs.insert_one(dict(doc)).inserted_id
    try:
        if os.path.exists(work):
            shutil.rmtree(work)
        os.makedirs(work)
        say("Started (%s, Excel covers %s)" % (KIND_LABELS[kind], per["label"]))
        if share_from and os.path.isdir(os.path.join(share_from, "database")):
            for part in ("database", "structure", "app"):
                if os.path.isdir(os.path.join(share_from, part)):
                    _link_tree(os.path.join(share_from, part), os.path.join(work, part))
            with open(os.path.join(share_from, "manifest.json"), encoding="utf-8") as fh:
                shared = json.load(fh)
            dbinfo, struct = shared["database"], shared.get("structure", {})
            say("Database, structure and config shared with %s (hard links, no extra space)"
                % os.path.relpath(share_from, root))
        else:
            dbinfo = dump_database(db, app_cfg, os.path.join(work, "database"), say)
            struct = dump_structure(db, os.path.join(work, "structure"))
            say("Structure: %s" % ", ".join("%s %d" % kv for kv in struct.items()))
            if not copy_config(config_path or "", os.path.join(work, "app")):
                doc["warnings"].append("config.yaml was not found, so it is not in the backup.")
        excel = excel_for_period(db, os.path.join(work, "excel"), per["since"], per["until"])
        say("Excel: %d file(s), %d ticket(s) created in the period"
            % (len(excel), sum(e["tickets"] for e in excel)))
        files = snapshot_files(upload_root, os.path.join(work, "files"), newest_files_dir(root))
        added = files.pop("added_sha256")
        if added:
            with open(os.path.join(work, "files-added.sha256"), "w", encoding="utf-8") as fh:
                for rel, sha in sorted(added.items()):
                    fh.write("%s  %s\n" % (sha, rel))
        say("Documents: %d in total, %d new (%s)" % (files["total"], files["added"], human(files["bytes_added"])))
        sums = _checksums(work)
        man = {"format": 1, "app": (app_cfg.get("app") or {}).get("name") or "Pulse", "kind": kind, "name": name,
               "label": per["label"], "first_day": per["first"].isoformat(), "last_day": per["last"].isoformat(),
               "since": per["since"].isoformat(), "until": per["until"].isoformat(), "manual": doc["manual"],
               "started_at": started.isoformat(), "timezone": timefmt.label(), "by": by,
               "database": dbinfo, "structure": struct, "tickets_total": dbinfo["collections"].get("records", 0),
               "excel": excel, "files": files, "checksums": sums}
        man["finished_at"] = utcnow().isoformat()
        write_manifest(work, man)
        os.replace(work, final)
        ok, problems = verify(final)
        size_new = _dir_size(final, new_only=True)
        if not ok:
            doc["warnings"].append("Check after writing found problems: %s" % "; ".join(problems[:5]))
        say("Checked: %s · new space used %s" % ("all checksums match" if ok else "PROBLEMS", human(size_new)))
        man.update(verified=ok, size_new=size_new)
        write_manifest(final, man)
        doc.update(status="warning" if doc["warnings"] else "ok", verified=ok, path=final, size_new=size_new,
                   tickets_total=man["tickets_total"], db_method=dbinfo["method"], excel_files=len(excel),
                   excel_tickets=sum(e["tickets"] for e in excel), files_total=files["total"],
                   files_added=files["added"], bytes_added=files["bytes_added"])
    except Exception as exc:  # any failure is reported, never left silent
        log.exception("Backup %s %s failed", kind, name)
        say("FAILED: %s" % exc)
        shutil.rmtree(work, ignore_errors=True)
        doc.update(status="failed", error=str(exc)[:1000])
    doc["finished_at"] = utcnow()
    doc["seconds"] = int(_time.time() - t0)
    doc["log"] = say.lines
    db.backup_runs.update_one({"_id": doc["_id"]}, {"$set": {k: v for k, v in doc.items() if k != "_id"}})
    return doc


# ------------------------------------------------------------------ keep rules
def _age_days(man: Dict, today: date) -> int:
    try:
        started = datetime.fromisoformat(man["started_at"])
    except (KeyError, ValueError):
        return 0
    loc = timefmt.to_local(started)
    return (today - loc.date()).days


def prune(root: str, cfg: Dict, today: Optional[date] = None, say=None) -> Dict:
    """Apply the keep rules. The newest backup of each kind is never removed."""
    today = today or timefmt.now_local().date()
    removed, db_removed = [], []
    keep_days = int(cfg.get("keep_years") or 3) * 366
    for kind in KINDS:
        found = backups(root, kind)
        for man in found[1:]:
            if _age_days(man, today) > keep_days:
                shutil.rmtree(man["path"], ignore_errors=True)
                removed.append(man["rel"])
        if kind == "daily":
            for man in found[1:]:
                dbdir = os.path.join(man["path"], "database")
                if os.path.isdir(man["path"]) and os.path.isdir(dbdir) \
                        and _age_days(man, today) > int(cfg.get("db_daily_days") or 60):
                    shutil.rmtree(dbdir, ignore_errors=True)
                    man = {k: v for k, v in man.items() if k not in ("path", "rel")}
                    man["checksums"] = {k: v for k, v in (man.get("checksums") or {}).items()
                                        if not k.startswith("database" + os.sep)}
                    man["database_removed"] = today.isoformat()
                    path = os.path.join(root, kind, man["name"])
                    write_manifest(path, man)
                    db_removed.append("%s/%s" % (kind, man["name"]))
        for stale in glob.glob(os.path.join(root, kind, ".*.partial")):
            if _time.time() - os.path.getmtime(stale) > 86400:
                shutil.rmtree(stale, ignore_errors=True)
    pre = sorted(glob.glob(os.path.join(root, "pre-restore", "*")))
    for old in pre[:-3]:
        shutil.rmtree(old, ignore_errors=True)
    if say and (removed or db_removed):
        say("Keep rules: %d backup(s) removed, database copy removed from %d old daily backup(s)"
            % (len(removed), len(db_removed)))
    return {"removed": removed, "db_removed": db_removed}


# ------------------------------------------------------------------ restore test
def restore_test(db, app_cfg: Dict, path: str) -> Dict:
    """Load a backup's database into a throwaway database and compare ticket counts."""
    with open(os.path.join(path, "manifest.json"), encoding="utf-8") as fh:
        man = json.load(fh)
    info = man.get("database") or {}
    target = "%s_restore_check" % db.name
    client = db.client
    want = (info.get("collections") or {}).get("records", 0)
    result = {"at": utcnow(), "backup": os.path.relpath(path, root_of(app_cfg)), "expected": want}
    try:
        client.drop_database(target)
        if info.get("method") == "mongodump":
            tool = _mongo_tool(app_cfg, "mongorestore")
            if not tool:
                raise BackupError("mongorestore is not installed")
            conf = _tool_config(app_cfg)
            try:
                res = subprocess.run([tool, "--config", conf, "--gzip", "--archive=%s" % os.path.join(path, info["file"]),
                                      "--nsFrom", "%s.*" % db.name, "--nsTo", "%s.*" % target, "--drop"],
                                     capture_output=True, text=True, timeout=4 * 3600)
            finally:
                os.unlink(conf)
            if res.returncode != 0:
                raise BackupError("mongorestore failed: %s" % (res.stderr or "").strip()[-400:])
        else:
            _load_json(client[target], os.path.join(path, "database", "json"), only=("records",))
        got = client[target].records.count_documents({})
        result.update(found=got, ok=got == want)
    except Exception as exc:
        result.update(ok=False, error=str(exc)[:500])
    finally:
        try:
            client.drop_database(target)
        except Exception:
            pass
    db.settings.update_one({"_id": STATE_ID}, {"$set": {"restore_test": result}}, upsert=True)
    return result


def _load_json(target_db, folder: str, only: Iterable[str] = (), drop: bool = True) -> Dict[str, int]:
    from bson import json_util

    counts = {}
    for path in sorted(glob.glob(os.path.join(folder, "*.jsonl.gz"))):
        name = os.path.basename(path)[:-len(".jsonl.gz")]
        if only and name not in only:
            continue
        if drop:
            target_db[name].drop()
        batch, n = [], 0
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    batch.append(json_util.loads(line))
                if len(batch) >= 1000:
                    target_db[name].insert_many(batch)
                    n += len(batch)
                    batch = []
        if batch:
            target_db[name].insert_many(batch)
            n += len(batch)
        counts[name] = n
    return counts


# ------------------------------------------------------------------ off-server copy, status, email
def copy_off_server(root: str, dest: str) -> Dict:
    if not dest:
        return {"status": "off"}
    tool = shutil.which("rsync")
    if not tool:
        return {"status": "failed", "error": "rsync is not installed on the server."}
    if not os.path.isdir(dest):
        return {"status": "failed", "error": "%s does not exist or is not mounted." % dest}
    res = subprocess.run([tool, "-aH", "--delete", "--exclude", "pre-restore/", root.rstrip("/") + "/",
                          dest.rstrip("/") + "/"], capture_output=True, text=True, timeout=6 * 3600)
    if res.returncode != 0:
        return {"status": "failed", "error": (res.stderr or "").strip()[-400:]}
    return {"status": "ok", "dest": dest, "at": utcnow()}


def disk(root: str) -> Dict:
    probe = root
    while probe and not os.path.exists(probe):
        probe = os.path.dirname(probe)
    try:
        du = shutil.disk_usage(probe or "/")
    except OSError:
        return {}
    return {"total": du.total, "used": du.used, "free": du.free, "free_ratio": du.free / du.total if du.total else 0,
            "low": du.total and du.free / du.total < LOW_DISK}


def write_status(db, app_cfg: Dict) -> Dict:
    root = root_of(app_cfg)
    last = db.backup_runs.find_one({"status": {"$ne": "running"}}, sort=[("started_at", -1)]) or {}
    cfg = settings(db)
    nxt = next_run(cfg, last_slot=state(db).get("last_slot", ""))
    out = {"updated_at": utcnow().isoformat(), "last": {k: str(last.get(k, "")) for k in
                                                        ("kind", "name", "status", "started_at", "error")},
           "next_run": nxt.isoformat() if nxt else None, "disk": disk(root)}
    try:
        with open(os.path.join(root, "status.json"), "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1, default=str)
    except OSError:
        pass
    return out


RESTORE_MD = """# Restoring Pulse from this folder

Every folder under daily/, weekly/ and monthly/ is a complete backup on its own:
manifest.json, database/ (full copy), structure/ (menus, screens, fields as JSON),
excel/ (tickets created in the period, one workbook per ticket type), files/ (all
uploaded documents) and app/config.yaml.

Run these on the server as root, from the app folder (for example /opt/pulse/app).
Always try --dry-run first: it only checks the backup and lists what would happen.

A. App lost, database fine
   Reinstall the app, copy back <backup>/app/config.yaml, then
   sudo bash scripts/restore.sh --files-only <backup>

B. Database damaged or deleted
   sudo bash scripts/restore.sh --dry-run <backup>
   sudo bash scripts/restore.sh <backup>
   The script stops Pulse, saves the current database into pre-restore/, restores
   the database and documents, then starts Pulse again.

C. Database and its copies unusable
   sudo bash scripts/restore.sh --structure-only <backup>
   then load tickets back from the Excel files (duplicates are skipped by ticket no.):
   flask --app wsgi backup import-excel <backup-folder-root>
   The audit trail and per-field history can't be rebuilt from Excel.

restore.sh refuses a backup whose checksums don't match its manifest.
"""


def email_result(db, app_cfg: Dict, runs: List[Dict], extra: Optional[Dict] = None) -> Dict:
    from flask import render_template

    from . import mailer

    cfg = settings(db)
    to = recipients(db, cfg)
    if not to:
        return {"status": "not sent", "error": "Nobody is chosen to get backup emails."}
    if not mailer.enabled(app_cfg):
        return {"status": "not sent", "error": "Email is not set up in config.yaml."}
    bad = [r for r in runs if r["status"] == "failed"]
    warn = [r for r in runs if r["status"] == "warning"]
    word = "FAILED" if bad else ("OK with warnings" if warn else "OK")
    app_name = (app_cfg.get("app") or {}).get("name") or "Pulse"
    names = ", ".join("%s %s" % (KIND_LABELS[r["kind"]], r["name"]) for r in runs)
    subject = "%s backup %s · %s" % (app_name, word, names)
    ctx = dict(app_name=app_name, runs=runs, word=word, extra=extra or {}, human=human,
               kind_labels=KIND_LABELS, tz=timefmt.label(), root=root_of(app_cfg),
               disk=disk(root_of(app_cfg)), base_url=(app_cfg.get("mail") or {}).get("base_url") or "")
    html = render_template("email/backup_result.html", **ctx)
    text = render_template("email/backup_result.txt", **ctx)
    try:
        mailer.send(app_cfg, to, [], subject, html, text)
        return {"status": "sent", "to": len(to)}
    except mailer.MailError as exc:
        return {"status": "failed", "error": str(exc)}


# ------------------------------------------------------------------ the night run
def _lock(db, what: str) -> bool:
    now = utcnow()
    res = db.settings.update_one(
        {"_id": STATE_ID, "$or": [{"running": None}, {"running.since": {"$lt": now - timedelta(hours=LOCK_HOURS)}}]},
        {"$set": {"running": {"since": now, "what": what}}})
    if res.matched_count:
        return True
    if db.settings.find_one({"_id": STATE_ID}) is None:
        try:
            db.settings.insert_one({"_id": STATE_ID, "running": {"since": now, "what": what}})
            return True
        except Exception:
            return False
    return False


def _unlock(db) -> None:
    db.settings.update_one({"_id": STATE_ID}, {"$set": {"running": None}})


def run_night(app, night: date, by: str = "schedule", kinds: Optional[List[str]] = None,
              send: bool = True) -> List[Dict]:
    """Every backup due at 00:00 on `night`, then keep rules, restore test (Sundays), off-server
    copy, status.json and one email with the result."""
    from .db import get_db

    db = get_db()
    app_cfg = app.config["PULSE"]
    if not _lock(db, "night %s" % night.isoformat()):
        raise BackupError("Another backup is running.")
    try:
        root = root_of(app_cfg)
        os.makedirs(root, exist_ok=True)
        with open(os.path.join(root, "RESTORE.md"), "w", encoding="utf-8") as fh:
            fh.write(RESTORE_MD)
        if night == timefmt.now_local().date():
            db.settings.update_one({"_id": STATE_ID}, {"$set": {"last_slot": night.isoformat()}})
        runs, daily_path = [], None
        for kind in kinds or kinds_for(night):
            doc = make_backup(db, app_cfg, app.config["UPLOAD_PATH"], period(kind, night), by,
                              share_from=daily_path if kind != "daily" else None,
                              config_path=app.config.get("PULSE_CONFIG_PATH", ""))
            if kind == "daily" and doc["status"] != "failed":
                daily_path = doc.get("path")
            runs.append(doc)
        return _after(db, app, runs, night, send)
    finally:
        _unlock(db)


def run_manual(app, by: str, send: bool = True) -> List[Dict]:
    from .db import get_db

    db = get_db()
    if not _lock(db, "manual"):
        raise BackupError("Another backup is running.")
    try:
        root = root_of(app.config["PULSE"])
        os.makedirs(root, exist_ok=True)
        doc = make_backup(db, app.config["PULSE"], app.config["UPLOAD_PATH"],
                          manual_period(timefmt.now_local()), by,
                          config_path=app.config.get("PULSE_CONFIG_PATH", ""))
        return _after(db, app, [doc], None, send)
    finally:
        _unlock(db)


def _after(db, app, runs: List[Dict], night: Optional[date], send: bool) -> List[Dict]:
    app_cfg = app.config["PULSE"]
    root = root_of(app_cfg)
    cfg = settings(db)
    say = RunLog(root, "after")
    extra = {"prune": prune(root, cfg, say=say)}
    _trim_log(root)
    if night and night.weekday() == 6 and cfg.get("restore_test"):
        daily = next((r for r in runs if r["kind"] == "daily" and r.get("path")), None)
        if daily:
            extra["restore_test"] = restore_test(db, app_cfg, daily["path"])
            say("Restore test: %s" % ("passed" if extra["restore_test"].get("ok") else "FAILED"))
    if cfg.get("copy_to"):
        extra["copy"] = copy_off_server(root, cfg["copy_to"])
        say("Off-server copy: %s %s" % (extra["copy"]["status"], extra["copy"].get("error", "")))
        db.settings.update_one({"_id": STATE_ID}, {"$set": {"copy": extra["copy"]}}, upsert=True)
    dk = disk(root)
    if dk.get("low"):
        extra["disk_low"] = True
    email = email_result(db, app_cfg, runs, extra) if send else {"status": "skipped"}
    for r in runs:
        r["email"] = email
        r["copy"] = extra.get("copy")
        db.backup_runs.update_one({"_id": r["_id"]}, {"$set": {"email": email, "copy": extra.get("copy")}})
    write_status(db, app_cfg)
    try:  # refresh the System health summary (red dot in the side bar) after every night
        from .sysinfo import health

        health(app, db)
    except Exception:
        log.exception("System health check after the backup failed")
    return runs


def due_night(cfg: Dict, st: Dict, now_local: datetime) -> Optional[date]:
    if not cfg.get("enabled"):
        return None
    hh, mm = (int(x) for x in cfg["run_at"].split(":"))
    if (now_local.hour, now_local.minute) < (hh, mm):
        return None
    slot = now_local.date().isoformat()
    return None if st.get("last_slot") == slot else now_local.date()


def tick(app) -> Optional[List[Dict]]:
    """One pass of the service loop: heartbeat, requests from the screen, the nightly slot."""
    from .db import get_db

    db = get_db()
    db.settings.update_one({"_id": BEAT_ID}, {"$set": {"beat": utcnow(), "pid": os.getpid()}}, upsert=True)
    st = state(db)
    req = st.get("requested")
    if req:
        db.settings.update_one({"_id": STATE_ID}, {"$set": {"requested": None}})
        if req.get("action") == "verify":
            return [verify_latest(app, by=req.get("by", ""))]
        return run_manual(app, by=req.get("by", "screen"))
    night = due_night(settings(db), st, timefmt.now_local())
    if night is None:
        return None
    claimed = db.settings.update_one({"_id": STATE_ID, "last_slot": {"$ne": night.isoformat()}},
                                     {"$set": {"last_slot": night.isoformat()}}, upsert=False)
    if not claimed.modified_count:
        if db.settings.find_one({"_id": STATE_ID}) is None:
            db.settings.insert_one({"_id": STATE_ID, "last_slot": night.isoformat(), "running": None})
        else:
            return None
    return run_night(app, night)


def work(app, once: bool = False, sleep: int = 30) -> int:
    n = 0
    while True:
        with app.app_context():
            try:
                done = tick(app)
                n += len(done or [])
            except BackupError as exc:
                log.warning("Backup skipped: %s", exc)
            except Exception:
                log.exception("Backup service loop failed; trying again shortly")
        if once:
            return n
        _time.sleep(sleep)


def worker_alive(db) -> bool:
    beat = (db.settings.find_one({"_id": BEAT_ID}) or {}).get("beat")
    if not beat:
        return False
    if beat.tzinfo is None:
        from datetime import timezone

        beat = beat.replace(tzinfo=timezone.utc)
    return (utcnow() - beat).total_seconds() < BEAT_STALE


def request(db, action: str, by: str) -> None:
    db.settings.update_one({"_id": STATE_ID}, {"$set": {"requested": {"action": action, "by": by, "at": utcnow()}}},
                           upsert=True)


def verify_latest(app, by: str = "") -> Dict:
    from .db import get_db

    db = get_db()
    root = root_of(app.config["PULSE"])
    found = backups(root)
    if not found:
        res = {"ok": False, "problems": ["No backup yet."], "at": utcnow(), "by": by}
    else:
        ok, problems = verify(found[0]["path"])
        res = {"ok": ok, "problems": problems, "backup": found[0]["rel"], "at": utcnow(), "by": by}
    db.settings.update_one({"_id": STATE_ID}, {"$set": {"verify": res}}, upsert=True)
    return res


# ------------------------------------------------------------------ restore (server only)
def restore(db, app_cfg: Dict, upload_root: str, path: str, mode: str = "full", dry_run: bool = False,
            force: bool = False, say=print) -> Dict:
    """Restore a backup. mode: full (database + documents), files (documents only), structure
    (menus, screens, fields, settings, users, counters only). The current database is saved into
    <root>/pre-restore/<time>/ first. Refuses a backup whose checksums don't match."""
    path = os.path.abspath(path)
    ok, problems = verify(path)
    with open(os.path.join(path, "manifest.json"), encoding="utf-8") as fh:
        man = json.load(fh)
    say("Backup: %s (%s, made %s)" % (path, man.get("label"), man.get("started_at")))
    if not ok:
        say("Checksum check FAILED:\n  " + "\n  ".join(problems))
        if not force:
            raise BackupError("The backup does not match its manifest; refusing to restore. "
                              "Pick another backup, or use --force if you accept the damage.")
    else:
        say("Checksum check passed.")
    info = man.get("database") or {}
    if mode == "full" and man.get("database_removed"):
        raise BackupError("This daily backup's database copy was removed by the keep rule on %s; "
                          "use a newer daily, or the weekly / monthly backup." % man["database_removed"])
    plan = {"full": ["save current database", "restore database (%s)" % info.get("method"), "restore documents"],
            "files": ["restore documents"],
            "structure": ["save current database", "restore menus, screens, fields, settings, users, counters"]}[mode]
    say("Steps: " + " → ".join(plan))
    if dry_run:
        say("Dry run: nothing changed.")
        return {"dry_run": True, "steps": plan}
    out = {"steps": plan}
    root = root_of(app_cfg)
    if mode in ("full", "structure"):
        pre = os.path.join(root, "pre-restore", timefmt.now_local().strftime("%Y-%m-%d_%H%M%S"))
        say("Saving the current database to %s" % pre)
        dump_database(db, app_cfg, os.path.join(pre, "database"), say)
        out["pre_restore"] = pre
    if mode == "full":
        if info.get("method") == "mongodump":
            tool = _mongo_tool(app_cfg, "mongorestore")
            if not tool:
                raise BackupError("mongorestore is not installed.")
            src_db = os.path.basename(info["file"]).replace("-db.archive.gz", "")
            conf = _tool_config(app_cfg)
            try:
                res = subprocess.run([tool, "--config", conf, "--gzip", "--archive=%s" % os.path.join(path, info["file"]),
                                      "--nsFrom", "%s.*" % src_db, "--nsTo", "%s.*" % db.name, "--drop"],
                                     capture_output=True, text=True, timeout=8 * 3600)
            finally:
                os.unlink(conf)
            if res.returncode != 0:
                raise BackupError("mongorestore failed: %s" % (res.stderr or "").strip()[-600:])
            say("Database restored with mongorestore.")
        else:
            counts = _load_json(db, os.path.join(path, "database", "json"))
            say("Database restored from JSON: %s" % ", ".join("%s %d" % kv for kv in counts.items()))
    if mode == "structure":
        from bson import json_util

        for name in STRUCTURE:
            src = os.path.join(path, "structure", name + ".json")
            if not os.path.isfile(src):
                continue
            with open(src, encoding="utf-8") as fh:
                docs = json_util.loads(fh.read())
            q = {"_id": {"$nin": list(RUNTIME_SETTINGS)}} if name == "settings" else {}
            db[name].delete_many(q)
            if docs:
                db[name].insert_many(docs)
            say("Structure: %s %d" % (name, len(docs)))
    if mode in ("full", "files"):
        n = restore_files(os.path.join(path, "files"), upload_root)
        say("Documents restored: %d file(s) into %s" % (n, upload_root))
        out["files"] = n
    from .db import ensure_indexes

    ensure_indexes(db)
    say("Indexes checked.")
    return out


def restore_files(src: str, upload_root: str) -> int:
    n = 0
    if not os.path.isdir(src):
        return 0
    for base, _, files in os.walk(src):
        for f in files:
            s = os.path.join(base, f)
            t = os.path.join(upload_root, os.path.relpath(s, src))
            os.makedirs(os.path.dirname(t), exist_ok=True)
            shutil.copy2(s, t)
            n += 1
    return n


def import_excel(db, folder: str, dry_run: bool = False, say=print) -> Dict:
    """Load tickets back from backup Excel files (case C). Reads the hidden data sheet of every
    workbook under folder; the newest copy of each ticket wins; tickets whose number already
    exists are skipped; tickets of a screen that does not exist are counted, not loaded."""
    from bson import json_util
    from openpyxl import load_workbook

    best = {}
    files = sorted(glob.glob(os.path.join(folder, "**", "*.xlsx"), recursive=True))
    for path in files:
        try:
            wb = load_workbook(path, read_only=True)
        except Exception as exc:
            say("Skipped %s: %s" % (path, exc))
            continue
        if DATA_SHEET not in wb.sheetnames:
            continue
        for row in wb[DATA_SHEET].iter_rows(min_row=2, values_only=True):
            if not row or not row[1]:
                continue
            blob = "".join(c for c in row[3:] if c)
            key = (str(row[0]), str(row[1]))
            if key not in best or str(row[2]) > best[key][0]:
                best[key] = (str(row[2]), blob)
        wb.close()
    screens = {str(s["_id"]) for s in db.screens.find({}, {"_id": 1})}
    out = {"files": len(files), "found": len(best), "loaded": 0, "skipped_existing": 0, "missing_screen": 0}
    for (sid, number), (_, blob) in sorted(best.items(), key=lambda kv: kv[0][1]):
        if sid not in screens:
            out["missing_screen"] += 1
            continue
        rec = json_util.loads(blob)
        if db.records.find_one({"$or": [{"_id": rec["_id"]}, {"screen_id": rec["screen_id"], "number": number}]},
                               {"_id": 1}):
            out["skipped_existing"] += 1
            continue
        if not dry_run:
            db.records.insert_one(rec)
        out["loaded"] += 1
    if out["loaded"] and not dry_run:
        from .indexing import reindex_records

        reindex_records(db)
    say("Excel files: %(files)d · tickets found: %(found)d · loaded: %(loaded)d · already there: "
        "%(skipped_existing)d · screen missing: %(missing_screen)d" % out)
    if dry_run:
        say("Dry run: nothing loaded.")
    return out


# ------------------------------------------------------------------ for the screen
def runs(db, kind: str = "", since=None, until=None, skip: int = 0, limit: int = 50) -> Tuple[List[Dict], int]:
    q = {}
    if kind in KINDS:
        q["kind"] = kind
    if since is not None:
        q["started_at"] = {"$gte": since, "$lt": until}
    total = db.backup_runs.count_documents(q)
    docs = list(db.backup_runs.find(q, {"log": 0}).sort("started_at", -1).skip(skip).limit(limit))
    return docs, total


def overview(db, app_cfg: Dict) -> Dict:
    root = root_of(app_cfg)
    found = backups(root) if os.path.isdir(root) else []
    per_kind = {}
    for kind in KINDS:
        mine = [m for m in found if m.get("kind") == kind]
        per_kind[kind] = {"count": len(mine), "newest": mine[0] if mine else None,
                          "oldest": mine[-1] if mine else None,
                          "space": sum(int(m.get("size_new") or 0) for m in mine)}
    st = state(db)
    cfg = settings(db)
    last = db.backup_runs.find_one({"status": {"$ne": "running"}}, sort=[("started_at", -1)])
    running = db.backup_runs.find_one({"status": "running"}, sort=[("started_at", -1)])
    nxt = next_run(cfg, last_slot=st.get("last_slot", ""))
    return {"root": root, "exists": os.path.isdir(root), "kinds": per_kind, "next_due": bool(nxt and nxt <= timefmt.now_local()), "last": last, "running": running,
            "state": st, "cfg": cfg, "next_run": next_run(cfg, last_slot=st.get("last_slot", "")),
            "disk": disk(root), "space": sum(k["space"] for k in per_kind.values()),
            "alive": worker_alive(db), "latest": found[0] if found else None, "all": found}


def safe_path(root: str, rel: str) -> str:
    """A path inside the backup folder, or BackupError. Symlinks can't lead outside."""
    rel = (rel or "").strip("/")
    full = os.path.realpath(os.path.join(root, rel))
    real_root = os.path.realpath(root)
    if full != real_root and not full.startswith(real_root + os.sep):
        raise BackupError("That path is outside the backup folder.")
    return full


def listing(root: str, rel: str) -> Dict:
    full = safe_path(root, rel)
    if not os.path.isdir(full):
        raise BackupError("No such folder.")
    rel = os.path.relpath(full, os.path.realpath(root))
    rel = "" if rel == "." else rel
    man = None
    if os.path.isfile(os.path.join(full, "manifest.json")):
        try:
            with open(os.path.join(full, "manifest.json"), encoding="utf-8") as fh:
                man = json.load(fh)
        except (OSError, ValueError):
            man = None
    entries = []
    for name in sorted(os.listdir(full)):
        if name.startswith("."):
            continue
        p = os.path.join(full, name)
        try:
            st = os.lstat(p)
        except OSError:
            continue
        is_dir = stat.S_ISDIR(st.st_mode)
        item = {"name": name, "rel": (rel + "/" + name).strip("/"), "dir": is_dir,
                "modified": datetime.fromtimestamp(st.st_mtime, tz=timefmt.tz()), "size": None, "count": None}
        if is_dir:
            try:
                item["count"] = len(os.listdir(p))
            except OSError:
                item["count"] = 0
            if man and name in ("database", "structure", "excel", "app"):
                item["size"] = _dir_size(p)
            elif man and name == "files":
                item["size"] = (man.get("files") or {}).get("bytes_total")
        else:
            item["size"] = st.st_size
        item["download"] = (not is_dir and name.endswith(DOWNLOADABLE) and "/app/" not in "/" + item["rel"] + "/"
                            and not item["rel"].startswith("pre-restore"))
        item["private"] = name == "app" or item["rel"].startswith("pre-restore") or "/app/" in "/" + item["rel"]
        entries.append(item)
    crumbs, acc = [], ""
    for part in [p for p in rel.split("/") if p]:
        acc = (acc + "/" + part).strip("/")
        crumbs.append((part, acc))
    return {"rel": rel, "entries": entries, "manifest": man, "crumbs": crumbs,
            "parent": "/".join(rel.split("/")[:-1]) if rel else None}
