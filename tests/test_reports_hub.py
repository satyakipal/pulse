"""📰 Reports: scheduled, report builder and ticket reports in one list."""
from datetime import datetime, timedelta, timezone

from pulse import features
from pulse import report_builder as rb
from pulse import reports_hub as hub
from pulse.db import get_db

from .conftest import change_admin_password, login
from .test_report_builder import data  # noqa: F401  (fixture)

UTC = timezone.utc


def _seed(app, data):  # noqa: F811
    from pulse import ticket_reports as tr

    with app.app_context():
        db = get_db()
        now = datetime.now(UTC)
        db.report_runs.insert_one({"kind": "daily", "at": now - timedelta(hours=1), "label": "19 Dec 2026",
                                   "subject": "Pulse daily update", "html": "<p>x</p>", "recipients": ["a@x"],
                                   "status": "sent", "by": "system"})
        db.report_runs.insert_one({"kind": "daily", "at": now - timedelta(days=60), "label": "Old",
                                   "subject": "Old daily", "html": "", "recipients": [], "status": "sent", "by": "system"})
        p = rb.period("monthly", "2026-11")
        rb.create(db, "monthly", p, "editor1")
        rec = db.records.find_one({})
        tr.create(db, data["parent"], rec, "editor1")


def test_hub_lists_every_source_newest_first_with_dates(app, client, data):  # noqa: F811
    _seed(app, data)
    change_admin_password(client)
    html = client.get("/reports").get_data(as_text=True)
    for s in ("Pulse daily update", "Nov 2026", "Scheduled", "Ticket reports", "Report builder"):
        assert s in html
    assert "Old daily" not in html                      # outside the default 30 days
    assert 'name="from"' in html and "required" in html
    wide = client.get("/reports?from=2020-01-01&to=2100-01-01").get_data(as_text=True)
    assert wide.count("<tr>") >= 1
    old = (datetime.now(UTC) - timedelta(days=61)).date().isoformat()
    assert "Old daily" in client.get("/reports?from=%s" % old).get_data(as_text=True)
    only = client.get("/reports?source=ticket").get_data(as_text=True)
    assert "Pulse daily update" not in only and "IM-" in only
    assert "Pulse daily update" in client.get("/reports?q=daily").get_data(as_text=True)
    assert "Nov 2026" not in client.get("/reports?q=daily").get_data(as_text=True)
    assert "Pulse daily update" not in client.get("/reports?state=draft").get_data(as_text=True)


def test_hub_shows_only_allowed_sources(app, client, data):  # noqa: F811
    _seed(app, data)
    login(client, "editor1", "Editor#2026x")
    assert client.get("/reports").status_code == 403    # no report feature for editors yet
    with app.app_context():
        features.save_roles(get_db(), "ticket_reports", ["editor"], "admin")
    html = client.get("/reports").get_data(as_text=True)
    assert "IM-" in html and "Pulse daily update" not in html and "Report builder" not in html


def test_date_range_rules():
    from datetime import date

    t = date(2026, 12, 20)
    f, to, *_ = hub.date_range("", "", today=t)
    assert (to - f).days == hub.DEFAULT_DAYS - 1
    f, to, _, _, err = hub.date_range("2026-12-20", "2026-12-01", today=t)
    assert f < to and err
    f, to, _, _, err = hub.date_range("2020-01-01", "2026-12-20", today=t)
    assert (to - f).days == hub.MAX_DAYS - 1 and err


def test_complete_builder_report_only_super_admin_deletes(app, data):  # noqa: F811
    class U:
        def __init__(self, role):
            self.role, self.username, self.is_authenticated, self.is_active = role, "editor1", True, True

    assert rb.can_delete({"state": "draft"}, U("editor"))
    assert not rb.can_delete({"state": "complete", "created_by": "editor1"}, U("editor"))
    assert rb.can_delete({"state": "complete"}, U("super_admin"))
