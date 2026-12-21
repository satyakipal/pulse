"""Scale package: stored keys and status groups, ID search in every year, 6-month text window,
500-result cap, ledger links, notification TTL, 1-year exports and background export jobs."""
import io
from datetime import timedelta

from openpyxl import load_workbook

from pulse import jobs
from pulse.db import get_db
from pulse.indexing import reindex_records, sync_status_groups
from pulse.menus import MenuRepository
from pulse.screens import ScreenRepository
from pulse.util import utcnow

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def _rec(app, **match):
    with app.app_context():
        return get_db().records.find_one({"data.%s" % k: v for k, v in match.items()})


def _age(app, rec, days):
    with app.app_context():
        get_db().records.update_one({"_id": rec["_id"]}, {"$set": {"created_at": utcnow() - timedelta(days=days)}})


def test_records_carry_keys_and_status_group(seeded, client, app):
    login(client, *EDITOR)
    _create(client, ref_no="Jira-4821", title="Card auth failing")
    rec = _rec(app, ref_no="Jira-4821")
    assert rec["number"] in rec["keys"] and "JIRA-4821" in rec["keys"]
    assert rec["sgroup"] == "open" and rec["closed_at"] is None
    with app.app_context():
        from types import SimpleNamespace

        from pulse.records import RecordRepository

        repo = RecordRepository(get_db(), app.config["UPLOAD_PATH"])
        screen = ScreenRepository(get_db()).by_slug("incident")
        who = SimpleNamespace(username="editor1", display_name="Editor")
        repo.update(screen, rec, {"status": "closed"}, {}, who)
        doc = get_db().records.find_one({"_id": rec["_id"]})
        assert doc["sgroup"] == "closed" and doc["closed_at"] is not None
        repo.update(screen, doc, {"status": "open"}, {}, who)
        doc = get_db().records.find_one({"_id": rec["_id"]})
        assert doc["sgroup"] == "open" and doc["closed_at"] is None and doc["reopened_at"] is not None
        # renaming a status option re-groups existing records
        f = next(x for x in screen["fields"] if x["key"] == "status")
        f["options"][0]["label"] = "Done"
        get_db().screens.update_one({"_id": screen["_id"]}, {"$set": {"fields": screen["fields"]}})
        assert sync_status_groups(get_db(), ScreenRepository(get_db()).get(screen["_id"])) == 1
        assert get_db().records.find_one({"_id": rec["_id"]})["sgroup"] == "closed"
        # reindex fills records saved before this version
        get_db().records.update_one({"_id": rec["_id"]}, {"$unset": {"keys": "", "sgroup": ""}})
        assert reindex_records(get_db()) == 1
        assert "JIRA-4821" in get_db().records.find_one({"_id": rec["_id"]})["keys"]


def test_id_search_every_year_text_search_six_months(seeded, client, app):
    login(client, *EDITOR)
    _create(client, ref_no="JIRA-100", title="Ancient outage")
    _age(app, _rec(app, ref_no="JIRA-100"), 800)
    # reference ID (case ignored, starts-with): found although it is 2 years old
    html = client.get("/m/list-incident?q=jira-10").get_data(as_text=True)
    assert "Ancient outage" in html and "searched every year" in html
    # plain text: only the last 6 months, with a pointer to older years
    html = client.get("/m/list-incident?q=Ancient").get_data(as_text=True)
    assert "Ancient outage" not in html and "in the last 6 months" in html
    year = (utcnow() - timedelta(days=800)).year
    html = client.get("/m/list-incident?q=Ancient&period=y%d" % year).get_data(as_text=True)
    assert "Ancient outage" in html
    # global search: ID found in every year; text not, with ledger links
    assert client.get("/search?q=JIRA-100").status_code in (200, 302)
    html = client.get("/search?q=Ancient").get_data(as_text=True)
    assert "No tickets match" in html and "List Incident" in html


def test_search_cap(seeded, client, app, monkeypatch):
    from pulse.main import routes

    monkeypatch.setattr(routes, "SEARCH_CAP", 2)
    login(client, *EDITOR)
    for i in range(3):
        _create(client, title="Batch delay %d" % i)
    html = client.get("/m/list-incident?q=Batch").get_data(as_text=True)
    assert "More than 2 results" in html and "of 2+" in html
    html = client.get("/m/list-incident").get_data(as_text=True)  # plain list: no cap
    assert "More than 2 results" not in html and "Showing 3 " in html


def test_ledger_mapping_and_sidebar(seeded, client, app):
    admin = app.test_client()
    change_admin_password(admin)
    with app.app_context():
        repo = MenuRepository(get_db())
        parent = repo.parents()[0]
        ledger = repo.ledger_for(parent)
        assert ledger["view"] == "list"
    html = admin.get("/admin/menus/%s/edit" % parent["_id"]).get_data(as_text=True)
    assert 'name="ledger_id"' in html and "Ledger (for older tickets)" in html
    post(admin, "/admin/menus/%s/edit" % parent["_id"],
         {"name": parent["name"], "emoji": parent["emoji"], "active": "1", "ledger_id": str(ledger["_id"])},
         page="/admin/menus/%s/edit" % parent["_id"])
    with app.app_context():
        assert get_db().menus.find_one({"_id": parent["_id"]})["ledger_id"] == ledger["_id"]
    assert "nav-badge" not in admin.get("/").get_data(as_text=True)  # no sidebar counts


def test_notifications_expire_after_a_week(app):
    with app.app_context():
        info = get_db().notifications.index_information()
    assert info["ttl_7d"]["expireAfterSeconds"] == 7 * 86400


def test_exports_one_year_and_background(seeded, client, app):
    login(client, *EDITOR)
    _create(client, title="Card auth failing")
    # direct download up to 100 days
    resp = client.get("/m/list-incident/export.xlsx?range=3m")
    assert resp.status_code == 200 and resp.mimetype.endswith("spreadsheetml.sheet")
    # more than a year is refused
    resp = client.get("/m/list-incident/export.xlsx?range=custom&from=2024-01-01&to=2025-06-30")
    assert resp.status_code == 302
    # a year: background job, listed under My exports
    resp = client.get("/m/list-incident/export.xlsx?range=year&year=%d" % utcnow().year)
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/exports")
    html = client.get("/exports").get_data(as_text=True)
    assert "List Incident" in html and "Queued" in html and "Available till" in html
    assert jobs.work(app, once=True) == 1
    html = client.get("/exports").get_data(as_text=True)
    assert "Completed" in html and "Download" in html
    with app.app_context():
        job = get_db().exports.find_one()
    assert job["ticket_type"] and job["rows"] == 1
    resp = client.get("/exports/%s/download" % job["_id"])
    ws = load_workbook(io.BytesIO(resp.data)).active
    assert any(r[0] and "-IM-" in str(r[0]) for r in ws.iter_rows(values_only=True))
    # other users can't see it
    other = app.test_client()
    login(other, "viewer1", "Viewer#2026x")
    assert other.get("/exports/%s/download" % job["_id"]).status_code == 404
    # delete, and expired ones are cleaned up by the worker
    post(client, "/exports/%s/delete" % job["_id"], page="/exports")
    with app.app_context():
        assert get_db().exports.count_documents({}) == 0
    client.get("/audit/export.xlsx?range=1y")
    with app.app_context():
        get_db().exports.update_many({}, {"$set": {"expires_at": utcnow() - timedelta(days=1)}})
        assert jobs.cleanup(get_db(), jobs.export_dir(app)) == 1
