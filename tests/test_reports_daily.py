"""Daily reporting: settings, schedule, data per track, email, in-app Reports with role access."""
from datetime import datetime, timedelta, timezone

from pulse import scheduled_reports as rep
from pulse.db import get_db
from werkzeug.datastructures import MultiDict

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def _form(**kw):
    base = {"run_at": "07:00", "days": ["0", "1", "2", "3", "4", "5", "6"], "window": "24h", "hours": "24",
            "sections": ["summary", "people"], "extra": ""}
    base.update(kw)
    return MultiDict([(k, x) for k, v in base.items() for x in (v if isinstance(v, list) else [v])])


def test_build_shows_activity_and_quiet_tracks(seeded, client, app):
    login(client, *EDITOR)
    _create(client, title="Card auth failing")
    _create(client, title="Second one", severity="p2")
    with app.app_context():
        db = get_db()
        rec = db.records.find_one({"data.title": "Second one"})
    # change status through the edit form so the audit has a status change
    post(client, "/s/incident/r/%s" % rec["_id"], {"severity": "p2", "status": "resolved", "title": "Second one",
         "detected_at": "2026-12-16T09:30", "ref_type": "jira"}, page="/s/incident/r/%s" % rec["_id"],
         content_type="multipart/form-data")
    with app.test_request_context():
        db = get_db()
        cfg = rep.settings(db)
        cfg["sections"] = [k for k, _ in rep.section_choices(db)]
        now = datetime.now(timezone.utc)
        msg = rep.build(db, cfg, now - timedelta(hours=1), now + timedelta(minutes=1), "Test window")
    html = msg["html"]
    assert "Incident Management" in html and "Card auth failing" in html
    assert "Resolved" in html and "Status changes" in html and "Who worked" in html
    assert "You get this email" not in html and "Yesterday" not in html
    assert "Incident Management: 2 created, 1 resolved or closed" in msg["text"]


def test_no_activity_one_liner(seeded, app):
    with app.test_request_context():
        db = get_db()
        cfg = rep.settings(db)
        cfg["sections"] = [k for k, _ in rep.section_choices(db)]
        now = datetime.now(timezone.utc)
        msg = rep.build(db, cfg, now - timedelta(hours=1), now, "Quiet")
    assert "No activity in this period" in msg["html"]


def test_settings_validation_and_schedule(seeded, app):
    with app.app_context():
        db = get_db()
        try:
            rep.save(db, _form(run_at="25:00"), "admin")
            assert False
        except rep.ReportError as exc:
            assert "run time" in str(exc)
        try:
            rep.save(db, _form(extra="not-an-email"), "admin")
            assert False
        except rep.ReportError:
            pass
        cfg = rep.save(db, _form(extra="lead@example.com, ops@example.com"), "admin")
        assert cfg["extra"] == ["lead@example.com", "ops@example.com"] and not cfg["enabled"]
        at = datetime(2026, 12, 19, 3, 30, tzinfo=timezone.utc)  # 07:30 GST
        assert rep.due_slot(cfg, at) is None  # disabled
        rep.set_enabled(db, True, "admin")
        cfg = rep.settings(db)
        assert rep.due_slot(cfg, at) == "2026-12-19 07:00"
        assert rep.due_slot(cfg, at - timedelta(hours=1)) is None          # before run time
        assert rep.due_slot(cfg, at + timedelta(hours=7)) is None          # too late
        cfg["last_slot"] = "2026-12-19 07:00"
        assert rep.due_slot(cfg, at) is None                               # already sent
        since, until, label = rep.window_for(dict(cfg, window="prev_day"), at)
        assert label == "Friday 18 December 2026" and (until - since) == timedelta(days=1)
        since, until, _ = rep.window_for(dict(cfg, window="12h"), at)
        assert until - since == timedelta(hours=12)


def test_tick_runs_once_when_enabled(seeded, app, monkeypatch):
    sent = []
    monkeypatch.setattr("pulse.mailer.enabled", lambda cfg: True)
    monkeypatch.setattr("pulse.mailer.send", lambda cfg, to, cc, s, h, t, reply_to="": sent.append((to, s)))
    with app.app_context():
        db = get_db()
        rep.save(db, _form(extra="lead@example.com"), "admin")
        now = datetime.now(timezone.utc)
        local = now.astimezone(timezone(timedelta(hours=4)))
        db.settings.update_one({"_id": rep.SETTINGS_ID}, {"$set": {"run_at": local.strftime("%H:%M")}})
        assert rep.tick(app) is None          # disabled: nothing runs
        rep.set_enabled(db, True, "admin")
    with app.test_request_context():
        first = rep.tick(app)
        second = rep.tick(app)
    assert first and first["status"] == "sent" and second is None
    assert sent and sent[0][0] == ["lead@example.com"]
    with app.app_context():
        assert get_db().report_runs.count_documents({}) == 1


def test_admin_pages_and_user_reports_access(seeded, client, app, monkeypatch):
    admin = app.test_client()
    change_admin_password(admin)
    html = admin.get("/admin/reports/daily").get_data(as_text=True)
    assert "Daily reporting is off" in html and "Enable reporting" in html and "Last N hours" in html
    post(admin, "/admin/reports/daily", dict(_form(), sections=["summary", "people"]), page="/admin/reports/daily")
    post(admin, "/admin/reports/daily/switch", {"on": "1"}, page="/admin/reports/daily")
    assert "Daily reporting is on" in admin.get("/admin/reports/daily").get_data(as_text=True)
    assert "DAILY UPDATE" in admin.get("/admin/reports/daily/preview").get_data(as_text=True)
    post(admin, "/admin/reports/daily/send", {}, page="/admin/reports/daily")
    with app.app_context():
        run = get_db().report_runs.find_one()
        assert run["status"] in ("not sent", "failed")
    assert run["label"] in admin.get("/admin/reports/history").get_data(as_text=True)
    # Editors need the role ticked in Tool access
    login(client, *EDITOR)
    assert client.get("/reports").status_code == 403
    assert "📰 Reports" not in client.get("/").get_data(as_text=True)
    post(admin, "/admin/users/tool-access", {"reports__roles": ["editor"]}, page="/admin/users/tool-access")
    assert "📰 Reports" in client.get("/").get_data(as_text=True)
    assert "Open" in client.get("/reports").get_data(as_text=True)
    assert "DAILY UPDATE" in client.get("/reports/%s/html" % run["_id"]).get_data(as_text=True)
    post(admin, "/admin/reports/daily/switch", {"on": "0"}, page="/admin/reports/daily")
    with app.app_context():
        assert rep.settings(get_db())["enabled"] is False
