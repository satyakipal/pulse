"""Round 13: no deleting records, Show cancelled toggle, locked and unique fields,
export worker heartbeat, Upcoming activity by ticket with tracked dates and table columns."""
from datetime import datetime, timedelta, timezone

from pulse import dashboard, jobs
from pulse.db import get_db
from pulse.records import RecordRepository
from pulse.screens import ScreenRepository, clean_options
from pulse.users import UserRepository

from .conftest import login, post
from .test_records import EDITOR, _create


def _screen(app):
    with app.app_context():
        return ScreenRepository(get_db()).by_slug("incident")


def _set_field(app, key, **flags):
    with app.app_context():
        sr = ScreenRepository(get_db())
        s = sr.by_slug("incident")
        f = next(x for x in s["fields"] if x["key"] == key)
        values = dict(f, **flags)
        for k, v in flags.items():
            values[k] = "1" if v else ""
        sr.save_field(s, values, field_id=f["id"])
        return next(x for x in sr.by_slug("incident")["fields"] if x["key"] == key)


def _add_cancelled_option(app):
    with app.app_context():
        sr = ScreenRepository(get_db())
        s = sr.by_slug("incident")
        f = next(x for x in s["fields"] if x["key"] == "status")
        sr.save_field(s, dict(f, options=f["options"] + clean_options(["Cancelled"], [], ["1"])), field_id=f["id"])


def test_cancelled_records_hidden_unless_toggled(seeded, client, app):
    _add_cancelled_option(app)
    login(client, *EDITOR)
    _create(client, title="Still open")
    _create(client, title="Called off", status="cancelled")
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "Show cancelled" in html and "Still open" in html and "Called off" not in html
    html = client.get("/m/list-incident?cancelled=1").get_data(as_text=True)
    assert "Called off" in html and "Still open" in html
    # picking the Cancelled status as a filter shows them too
    assert "Called off" in client.get("/m/list-incident?status=cancelled").get_data(as_text=True)
    # My records and the top search follow the same rule
    assert "Called off" not in client.get("/my").get_data(as_text=True)
    assert "Called off" in client.get("/my?cancelled=1").get_data(as_text=True)
    assert "Called off" not in client.get("/search?q=Called").get_data(as_text=True)
    assert "Called off" in client.get("/search?q=Called&cancelled=1").get_data(as_text=True)


def test_locked_and_unique_fields(seeded, client, app):
    ref = _set_field(app, "ref_no", unique=True)
    assert ref["unique"] and ref["locked"]  # unique fields are always locked
    _set_field(app, "ref_type", unique=True)
    login(client, *EDITOR)
    _create(client, title="First", ref_no="JIRA-1", ref_type="jira")
    resp = _create(client, title="Second", ref_no="jira-1 ", ref_type="jira")
    assert "already used by" in resp.get_data(as_text=True)
    with app.app_context():
        assert get_db().records.count_documents({}) == 1
    # same Ref ID with another Ref Type is fine
    _create(client, title="Third", ref_no="JIRA-1", ref_type="email")
    with app.app_context():
        rec = get_db().records.find_one({"data.title": "First"})
        assert get_db().records.count_documents({}) == 2
    url = "/s/incident/r/%s" % rec["_id"]
    html = client.get(url).get_data(as_text=True)
    assert "🔒" in html
    # an edit cannot change the locked Ref ID
    post(client, url, {"severity": "p1", "status": "open", "title": "First edited", "ref_no": "CHANGED",
                       "ref_type": "email", "detected_at": "2026-12-16T09:30"}, page=url,
         content_type="multipart/form-data")
    with app.app_context():
        rec = get_db().records.find_one({"_id": rec["_id"]})
    assert rec["data"]["title"] == "First edited"
    assert rec["data"]["ref_no"] == "JIRA-1" and rec["data"]["ref_type"] == "jira"
    with app.app_context():  # indexed at start-up (and when the admin saves the field)
        RecordRepository.ensure_indexes(get_db())
        assert "u_ref_no" in get_db().records.index_information()


def test_records_cannot_be_deleted(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        rec = get_db().records.find_one()
    assert 'title="Delete"' not in client.get("/m/list-incident").get_data(as_text=True)
    url = "/s/incident/r/%s/delete" % rec["_id"]
    assert post(client, url, page="/m/list-incident").status_code in (404, 405)


def test_worker_heartbeat(app):
    with app.app_context():
        db = get_db()
        assert not jobs.worker_alive(db)
        jobs.beat(db)
        assert jobs.worker_alive(db)
        db.settings.update_one({"_id": jobs.HEARTBEAT_ID}, {"$set": {"at": datetime.now(timezone.utc) - timedelta(minutes=5)}})
        assert not jobs.worker_alive(db)
    assert jobs.work(app, once=True) == 0  # the service records a heartbeat each round
    with app.app_context():
        assert jobs.worker_alive(get_db())


def test_upcoming_one_row_per_ticket_tracked_fields_only(seeded, app):
    with app.app_context():
        db = get_db()
        sr = ScreenRepository(db)
        s = sr.by_slug("incident")
        tab = s["tabs"][0]["id"]
        sr.save_field(s, {"tab_id": tab, "label": "Follow up", "control": "date", "upcoming": "1"})
        sr.save_field(sr.by_slug("incident"), {"tab_id": tab, "label": "Plan", "control": "table",
                                               "columns": [{"key": "step", "label": "Step", "control": "text",
                                                            "data_type": "string", "required": False, "options": []},
                                                           {"key": "due", "label": "Due", "control": "date",
                                                            "data_type": "date", "required": False, "options": [],
                                                            "upcoming": True}]})
        s = sr.by_slug("incident")
        today = datetime.now(timezone(timedelta(hours=4))).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        rr = RecordRepository(db, app.config["UPLOAD_PATH"])
        from types import SimpleNamespace

        who = SimpleNamespace(username="editor1", display_name="Editor")
        base = {"severity": "p1", "status": "open", "detected_at": today}
        rr.create(s, dict(base, title="Two dates", follow_up=today + timedelta(days=2),
                          plan=[{"step": "a", "due": today + timedelta(days=1)}],
                          resolved_at=today + timedelta(days=1)), {}, who, acronym="IM")
        rr.create(s, dict(base, title="Untracked only", resolved_at=today + timedelta(days=1)), {}, who, acronym="IM")
        rr.create(s, dict(base, title="Too far", follow_up=today + timedelta(days=20)), {}, who, acronym="IM")
    with app.test_request_context("/"):
        d = dashboard.overview(get_db(), UserRepository(get_db()).find_by_username("admin"), {})
    titles = [u["rec"]["data"]["title"] for u in d["upcoming"]]
    assert titles == ["Two dates"]  # one row per ticket; untracked and >7 days left out
    u = d["upcoming"][0]
    assert u["field"] == "Due (Plan)" and u["more"] == 1
    assert d["kpi"]["due7"] == 1
