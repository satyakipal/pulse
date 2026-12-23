"""Backup and disaster recovery: periods, the backup folder, keep rules, restore, Excel import."""
import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from pulse import backup as bk
from pulse.db import get_db

from .conftest import change_admin_password, csrf_from

UTC = timezone.utc


def _rec(db, screen, n, created, comments=None, data=None):
    doc = {"screen_id": screen["_id"], "number": "12-26-IM-%03d" % n, "created_at": created,
           "updated_at": created, "created_by": "editor1", "updated_by": "editor1", "owner": "editor1",
           "data": dict({"title": "Ticket %d" % n}, **(data or {})), "comments": comments or [], "history": []}
    return db.records.insert_one(doc).inserted_id


@pytest.fixture
def bapp(app, seeded, tmp_path):
    app.config["PULSE"]["backup"] = {"path": str(tmp_path / "pulse-system-backup")}
    cfg = tmp_path / "config.yaml"
    cfg.write_text("app:\n  secret_key: s3cret\n")
    app.config["PULSE_CONFIG_PATH"] = str(cfg)
    up = app.config["UPLOAD_PATH"]
    os.makedirs(os.path.join(up, "incident", "a"), exist_ok=True)
    with open(os.path.join(up, "incident", "a", "rca.pdf"), "wb") as fh:
        fh.write(b"%PDF first file")
    with app.app_context():
        db = get_db()
        # 19 Dec 2026 10:00 GST = 06:00 UTC; 12 Dec (previous week); 2 Nov (previous month)
        _rec(db, seeded, 1, datetime(2026, 12, 19, 6, 0, tzinfo=UTC),
             comments=[{"id": "c1", "text": "Fix deployed", "by": "editor1", "at": datetime(2026, 12, 19, 7, tzinfo=UTC)}])
        _rec(db, seeded, 2, datetime(2026, 12, 12, 6, 0, tzinfo=UTC))
        _rec(db, seeded, 3, datetime(2026, 11, 2, 6, 0, tzinfo=UTC))
    return app


def test_periods_week_ends_friday_month_ends_last_day():
    d = bk.period("daily", date(2026, 12, 20))
    assert d["name"] == "2026-12-20" and d["first"] == d["last"] == date(2026, 12, 19)
    assert d["since"] == datetime(2026, 12, 18, 20, 0, tzinfo=UTC)          # 19 Dec 00:00 GST
    w = bk.period("weekly", date(2026, 12, 19))                              # Saturday 00:00
    assert (w["first"], w["last"]) == (date(2026, 12, 12), date(2026, 12, 18))
    assert w["first"].weekday() == 5 and w["last"].weekday() == 4 and w["name"] == "2026-W51"
    m = bk.period("monthly", date(2027, 1, 1))
    assert (m["first"], m["last"], m["name"]) == (date(2026, 12, 1), date(2026, 12, 31), "2026-12")
    assert bk.kinds_for(date(2026, 12, 19)) == ["daily", "weekly"]           # Friday has just ended
    assert bk.kinds_for(date(2027, 1, 1)) == ["daily", "monthly"]
    assert bk.kinds_for(date(2026, 12, 21)) == ["daily"]


def test_night_backup_folder_excel_files_and_manifest(bapp):
    with bapp.app_context():
        runs = bk.run_night(bapp, date(2026, 12, 20), send=False)
    assert [r["status"] for r in runs] == ["ok"]
    root = bk.root_of(bapp.config["PULSE"])
    path = os.path.join(root, "daily", "2026-12-20")
    man = json.load(open(os.path.join(path, "manifest.json")))
    assert man["verified"] and man["database"]["method"] == "json"
    assert os.path.isfile(os.path.join(path, "database", "json", "records.jsonl.gz"))
    for name in ("menus", "screens", "settings", "users", "counters"):
        assert os.path.isfile(os.path.join(path, "structure", name + ".json"))
    assert [e["tickets"] for e in man["excel"]] == [1]                       # only the 19 Dec ticket
    assert os.path.isfile(os.path.join(path, "files", "incident", "a", "rca.pdf"))
    assert man["files"] == {"total": 1, "added": 1, "bytes_total": 15, "bytes_added": 15}
    assert os.path.isfile(os.path.join(root, "RESTORE.md"))
    conf = os.path.join(path, "app", "config.yaml")
    assert os.path.isfile(conf) and oct(os.stat(conf).st_mode & 0o777) == "0o600"
    assert "git" not in json.dumps(man).lower()
    from openpyxl import load_workbook

    wb = load_workbook(os.path.join(path, man["excel"][0]["file"]))
    sheet = wb[wb.sheetnames[0]]
    rows = list(sheet.iter_rows(values_only=True))
    assert rows[1][0] == "12-26-IM-001" and "Fix deployed" in rows[1][-2]
    assert wb[bk.DATA_SHEET].sheet_state == "hidden"


def test_weekly_shares_daily_database_and_documents_are_hard_links(bapp):
    with bapp.app_context():
        bk.run_night(bapp, date(2026, 12, 18), send=False)
        runs = bk.run_night(bapp, date(2026, 12, 19), send=False)            # Saturday: daily + weekly
    assert [(r["kind"], r["status"]) for r in runs] == [("daily", "ok"), ("weekly", "ok")]
    root = bk.root_of(bapp.config["PULSE"])
    weekly = os.path.join(root, "weekly", "2026-W51")
    man = json.load(open(os.path.join(weekly, "manifest.json")))
    assert man["excel"][0]["tickets"] == 1                                   # 12 Dec ticket, Sat 12 – Fri 18
    a = os.stat(os.path.join(root, "daily", "2026-12-18", "files", "incident", "a", "rca.pdf"))
    b = os.stat(os.path.join(weekly, "files", "incident", "a", "rca.pdf"))
    assert a.st_ino == b.st_ino                                              # same file, no extra space
    d = os.path.join(root, "daily", "2026-12-19", "database", "json", "records.jsonl.gz")
    w = os.path.join(weekly, "database", "json", "records.jsonl.gz")
    assert os.stat(d).st_ino == os.stat(w).st_ino
    assert runs[0]["files_added"] == 0 and man["files"]["total"] == 1


def test_verify_catches_damage_and_restore_refuses(bapp):
    with bapp.app_context():
        bk.run_night(bapp, date(2026, 12, 20), send=False)
        path = os.path.join(bk.root_of(bapp.config["PULSE"]), "daily", "2026-12-20")
        assert bk.verify(path)[0]
        with open(os.path.join(path, "structure", "menus.json"), "a") as fh:
            fh.write(" ")
        ok, problems = bk.verify(path)
        assert not ok and "structure/menus.json" in problems[0]
        with pytest.raises(bk.BackupError):
            bk.restore(get_db(), bapp.config["PULSE"], bapp.config["UPLOAD_PATH"], path, say=lambda *_: None)


def test_full_restore_brings_back_database_and_documents(bapp):
    with bapp.app_context():
        db = get_db()
        bk.run_night(bapp, date(2026, 12, 20), send=False)
        path = os.path.join(bk.root_of(bapp.config["PULSE"]), "daily", "2026-12-20")
        db.records.delete_many({})
        os.remove(os.path.join(bapp.config["UPLOAD_PATH"], "incident", "a", "rca.pdf"))
        out = bk.restore(db, bapp.config["PULSE"], bapp.config["UPLOAD_PATH"], path, dry_run=True,
                         say=lambda *_: None)
        assert out["dry_run"] and db.records.count_documents({}) == 0
        bk.restore(db, bapp.config["PULSE"], bapp.config["UPLOAD_PATH"], path, say=lambda *_: None)
        assert db.records.count_documents({}) == 3
        assert os.path.isfile(os.path.join(bapp.config["UPLOAD_PATH"], "incident", "a", "rca.pdf"))
        assert os.listdir(os.path.join(bk.root_of(bapp.config["PULSE"]), "pre-restore"))


def test_rebuild_from_structure_and_excel(bapp):
    with bapp.app_context():
        db = get_db()
        for night in (date(2026, 11, 3), date(2026, 12, 13), date(2026, 12, 20)):
            bk.run_night(bapp, night, kinds=["daily"], send=False)
        root = bk.root_of(bapp.config["PULSE"])
        newest = os.path.join(root, "daily", "2026-12-20")
        db.records.delete_many({})
        db.menus.delete_many({})
        db.screens.delete_many({})
        bk.restore(db, bapp.config["PULSE"], bapp.config["UPLOAD_PATH"], newest, mode="structure",
                   say=lambda *_: None)
        assert db.screens.count_documents({}) == 1 and db.menus.count_documents({}) >= 2
        res = bk.import_excel(db, root, say=lambda *_: None)
        assert res["loaded"] == 3 and res["skipped_existing"] == 0
        assert sorted(r["number"] for r in db.records.find()) == ["12-26-IM-001", "12-26-IM-002", "12-26-IM-003"]
        r1 = db.records.find_one({"number": "12-26-IM-001"})
        assert r1["comments"][0]["text"] == "Fix deployed"
        assert bk.import_excel(db, root, say=lambda *_: None)["skipped_existing"] == 3


def test_keep_rules_remove_old_backups_and_old_daily_database(bapp):
    with bapp.app_context():
        bk.run_night(bapp, date(2026, 12, 20), send=False)
        root = bk.root_of(bapp.config["PULSE"])
        old = os.path.join(root, "daily", "2026-12-20")
        bk.run_manual(bapp, by="t", send=False)
        cfg = dict(bk.DEFAULTS, keep_years=3, db_daily_days=60)
        bk.prune(root, cfg, today=date.today() + timedelta(days=70))
        assert not os.path.isdir(os.path.join(old, "database"))
        man = json.load(open(os.path.join(old, "manifest.json")))
        assert man["database_removed"] and bk.verify(old)[0]
        with pytest.raises(bk.BackupError):
            bk.restore(get_db(), bapp.config["PULSE"], bapp.config["UPLOAD_PATH"], old, say=lambda *_: None)
        bk.prune(root, cfg, today=date.today() + timedelta(days=3 * 366 + 2))
        left = bk.backups(root, "daily")
        assert len(left) == 1                                                # newest is always kept


def test_restore_test_and_schedule_slot(bapp):
    with bapp.app_context():
        db = get_db()
        bk.run_night(bapp, date(2026, 12, 20), send=False)
        res = bk.restore_test(db, bapp.config["PULSE"], os.path.join(bk.root_of(bapp.config["PULSE"]),
                                                                        "daily", "2026-12-20"))
        assert res["ok"] and res["found"] == 3
        cfg = bk.settings(db)
        st = {}
        gst = timezone(timedelta(hours=4))
        assert bk.due_night(cfg, st, datetime(2026, 12, 21, 0, 0, 30, tzinfo=gst)) == date(2026, 12, 21)
        assert bk.due_night(cfg, {"last_slot": "2026-12-21"}, datetime(2026, 12, 21, 3, tzinfo=gst)) is None
        assert bk.due_night(dict(cfg, enabled=False), st, datetime(2026, 12, 21, 3, tzinfo=gst)) is None


def test_failed_run_is_recorded_and_lock_released(bapp, monkeypatch):
    def boom(*a, **k):
        raise OSError("No space left on device")

    monkeypatch.setattr(bk, "excel_for_period", boom)
    with bapp.app_context():
        runs = bk.run_night(bapp, date(2026, 12, 20), send=False)
        db = get_db()
        assert runs[0]["status"] == "failed" and "No space" in runs[0]["error"]
        assert not os.path.exists(os.path.join(bk.root_of(bapp.config["PULSE"]), "daily", "2026-12-20"))
        assert db.backup_runs.find_one({"status": "failed"})
        assert bk.state(db).get("running") is None


def test_email_goes_to_configured_list(bapp, monkeypatch):
    from pulse import mailer

    sent = []
    monkeypatch.setattr(mailer, "enabled", lambda cfg: True)
    monkeypatch.setattr(mailer, "send", lambda cfg, to, cc, subject, html, text: sent.append((to, subject, html)))
    with bapp.app_context():
        db = get_db()
        db.settings.update_one({"_id": bk.SETTINGS_ID}, {"$set": {"extra": ["ops@example.com"]}}, upsert=True)
        runs = bk.run_night(bapp, date(2026, 12, 20))
    assert runs[0]["email"]["status"] == "sent"
    assert sent[0][0] == ["ops@example.com"] and "backup OK" in sent[0][1] and "2026-12-20" in sent[0][2]


def test_backup_pages_super_admin_only(bapp, client):
    with bapp.app_context():
        bk.run_night(bapp, date(2026, 12, 20), send=False)
    from .conftest import login

    other = bapp.test_client()
    login(other, "editor1", "Editor#2026x")
    assert other.get("/admin/backups").status_code in (302, 403)
    change_admin_password(client)
    for url in ("/admin/backups", "/admin/backups/history", "/admin/backups/folders",
                "/admin/backups/folders?path=daily/2026-12-20", "/admin/backups/recovery",
                "/admin/backups/recovery?backup=daily/2026-12-20&case=C", "/admin/backups/settings"):
        res = client.get(url)
        assert res.status_code == 200, url
    page = client.get("/admin/backups").get_data(as_text=True)
    assert "Back up now" in page and "2026-12-20" in page and "not running" in page
    hist = client.get("/admin/backups/history?from=2026-01-01&to=2026-12-31&kind=daily").get_data(as_text=True)
    assert "2026-12-20" in hist                                             
    hist = client.get("/admin/backups/history").get_data(as_text=True)
    assert "2026-12-20" in hist and 'name="from"' in hist
    folder = client.get("/admin/backups/folders?path=daily/2026-12-20/excel").get_data(as_text=True)
    assert "Download" in folder and ".xlsx" in folder
    root_page = client.get("/admin/backups/folders?path=daily/2026-12-20").get_data(as_text=True)
    assert "server only" in root_page
    assert client.get("/admin/backups/download?path=daily/2026-12-20/manifest.json").status_code == 200
    assert client.get("/admin/backups/download?path=daily/2026-12-20/app/config.yaml").status_code == 404
    assert client.get("/admin/backups/download?path=../../etc/passwd").status_code == 404
    assert client.get("/admin/backups/folders?path=../..", follow_redirects=True).status_code == 200
    rec = client.get("/admin/backups/recovery?backup=daily/2026-12-20&case=B").get_data(as_text=True)
    assert "restore.sh --dry-run" in rec and "/daily/2026-12-20" in rec
    with bapp.app_context():
        run = get_db().backup_runs.find_one()
    assert "Log" in client.get("/admin/backups/history/%s" % run["_id"]).get_data(as_text=True)


def test_settings_save_and_back_up_now_request(bapp, client):
    change_admin_password(client)
    page = client.get("/admin/backups/settings").get_data(as_text=True)
    res = client.post("/admin/backups/settings", data={
        "csrf_token": csrf_from(page), "run_at": "00:00", "keep_years": "3",
        "db_daily_days": "60", "extra": "ops@example.com, dba@example.com", "copy_to": "/mnt/dr-share/pulse",
        "restore_test": "1"}, follow_redirects=True)
    assert "Backup settings saved" in res.get_data(as_text=True)
    with bapp.app_context():
        cfg = bk.settings(get_db())
    assert cfg["extra"] == ["ops@example.com", "dba@example.com"] and cfg["copy_to"] == "/mnt/dr-share/pulse"
    bad = client.post("/admin/backups/settings", data={
        "csrf_token": csrf_from(page), "run_at": "00:00", "keep_years": "3", "db_daily_days": "60",
        "copy_to": bk.root_of(bapp.config["PULSE"]) + "/x"}, follow_redirects=True).get_data(as_text=True)
    assert "outside the backup folder" in bad
    page = client.get("/admin/backups").get_data(as_text=True)
    res = client.post("/admin/backups/now", data={"csrf_token": csrf_from(page)}, follow_redirects=True)
    assert "not running" in res.get_data(as_text=True)
    with bapp.app_context():
        assert bk.state(get_db())["requested"]["action"] == "run"
        done = bk.tick(bapp)                                                 # the service picks it up
        assert done and done[0]["manual"] and done[0]["status"] == "ok"
        assert bk.worker_alive(get_db())


def test_switch_automatic_backups_off_and_on(bapp, client, monkeypatch):
    from pulse import readiness, timefmt

    from .conftest import login

    now = timefmt.now_local().replace(hour=9, minute=0)
    monkeypatch.setattr(timefmt, "now_local", lambda: now)
    change_admin_password(client)
    page = client.get("/admin/backups").get_data(as_text=True)
    assert 'aria-checked="true"' in page                                     # on by default
    with bapp.app_context():
        assert bk.settings(get_db())["enabled"] is True

    def switch(c, on, page):
        return c.post("/admin/backups/switch", data={"csrf_token": csrf_from(page), "on": on}, follow_redirects=True)

    other = bapp.test_client()
    login(other, "editor1", "Editor#2026x")
    res = other.post("/admin/backups/switch", data={"csrf_token": csrf_from(other.get("/").get_data(as_text=True)),
                                                    "on": "0"})
    assert res.status_code in (302, 403)
    with bapp.app_context():
        assert bk.settings(get_db())["enabled"] is True                      # an editor cannot switch it

    page = switch(client, "0", page).get_data(as_text=True)
    assert 'aria-checked="false"' in page and "Switched off by" in page
    with bapp.app_context():
        assert bk.tick(bapp) is None and get_db().backup_runs.count_documents({}) == 0
        checks = {r["name"]: r["status"] for r in readiness.checks(bapp)}
        assert checks["Nightly schedule"] == "FAIL"
        bk.request(get_db(), "run", "admin")
        assert bk.tick(bapp)[0]["manual"]                                    # Back up now still works

    form = client.get("/admin/backups/settings").get_data(as_text=True)      # saving Settings leaves the switch alone
    client.post("/admin/backups/settings", data={"csrf_token": csrf_from(form), "run_at": "00:00",
                                                 "keep_years": "3", "db_daily_days": "60"})
    with bapp.app_context():
        assert bk.settings(get_db())["enabled"] is False
    assert client.post("/admin/backups/switch", data={"csrf_token": csrf_from(page), "on": "x"}).status_code == 400

    res = switch(client, "1", page).get_data(as_text=True)
    assert 'aria-checked="true"' in res and "it starts now" in res
    with bapp.app_context():
        runs = bk.tick(bapp)
        assert runs and not runs[0].get("manual") and runs[0]["name"] == now.date().isoformat()


def test_cli_run_list_verify_restore_dry_run(bapp):
    runner = bapp.test_cli_runner()
    res = runner.invoke(args=["backup", "run", "--night", "2026-12-19", "--no-email"])
    assert res.exit_code == 0, res.output
    assert "weekly" in res.output and "2026-W51" in res.output
    assert "daily/2026-12-19" in runner.invoke(args=["backup", "list"]).output
    assert "all checksums match" in runner.invoke(args=["backup", "verify"]).output
    path = os.path.join(bk.root_of(bapp.config["PULSE"]), "daily", "2026-12-19")
    out = runner.invoke(args=["backup", "restore", "--dry-run", path]).output
    assert "Dry run" in out and "Checksum check passed" in out
    out = runner.invoke(args=["backup", "restore", path], input="wrong\n").output
    assert "Cancelled" in out
    out = runner.invoke(args=["backup", "import-excel", "--dry-run", bk.root_of(bapp.config["PULSE"])]).output
    assert "already there: 3" in out or "loaded: 0" in out


def test_prod_reset_clears_backup_runs(bapp):
    from pulse.cli import reset_for_golive

    with bapp.app_context():
        db = get_db()
        bk.run_night(bapp, date(2026, 12, 20), send=False)
        reset_for_golive(db, bapp.config["UPLOAD_PATH"])
        assert db.backup_runs.count_documents({}) == 0


def test_check_ready_reports_fails_then_passes_backup_items(bapp):
    from pulse import readiness

    runner = bapp.test_cli_runner()
    res = runner.invoke(args=["check-ready"])
    assert res.exit_code == 1 and "NOT READY" in res.output
    assert "Latest backup" in res.output and "none yet" in res.output
    with bapp.app_context():
        bk.run_manual(bapp, by="t", send=False)
        get_db().settings.update_one({"_id": bk.BEAT_ID}, {"$set": {"beat": datetime.now(UTC)}}, upsert=True)
        results = {r["name"]: r["status"] for r in readiness.checks(bapp, deep=True)}
    assert results["Latest backup"] == "PASS" and results["Checksums of latest"] == "PASS"
    assert results["pulse-backup (nightly backups)"] == "PASS" and results["Backup folder"] == "PASS"
    assert results["Database copy to restore from"] == "PASS"
    assert results["pulse-worker (exports, daily report)"] == "FAIL"           # no export worker in tests
    assert results["Hard links in backup folder"] == "PASS"
    with bapp.app_context():
        from pulse.jobs import beat

        beat(get_db())
        results = {r["name"]: r["status"] for r in readiness.checks(bapp)}
    assert results["pulse-worker (exports, daily report)"] == "PASS"


def test_system_health_page_report_and_red_dot(bapp, client):
    with bapp.app_context():
        bk.run_night(bapp, date(2026, 12, 20), send=False)
    change_admin_password(client)
    page = client.get("/admin/system").get_data(as_text=True)
    assert "Needs action" in page and "Server capacity" in page and "Data handled" in page
    assert "Backups" in page and "Latest backup" in page and "Tickets created per month" in page
    assert "3" in page and "documents" in page
    assert 'class="nav-alert"' in client.get("/admin/users").get_data(as_text=True)   # a check failed
    pdf = client.get("/admin/system/report.pdf")
    assert pdf.status_code == 200 and pdf.data[:4] == b"%PDF"
    from .conftest import login

    other = bapp.test_client()
    login(other, "editor1", "Editor#2026x")
    assert other.get("/admin/system").status_code in (302, 403)
    with bapp.app_context():
        get_db().settings.update_one({"_id": "system_health"}, {"$set": {"fail": 0}})
    assert 'class="nav-alert"' not in client.get("/admin/users").get_data(as_text=True)
