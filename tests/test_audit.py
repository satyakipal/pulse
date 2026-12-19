from datetime import datetime, timedelta, timezone

from pulse.db import get_db

from .conftest import login, post
from .test_records import EDITOR, _create


def _record(app, **query):
    with app.app_context():
        return get_db().records.find_one(query)


def test_create_update_delete_are_audited_with_user_and_changes(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    rec = _record(app)
    url = "/s/incident/r/%s" % rec["_id"]
    post(client, url, {"severity": "p1", "status": "resolved", "title": "Card auth failing",
                       "ref_type": "jira", "detected_at": "2026-12-16T09:30"}, page=url,
         content_type="multipart/form-data")
    with app.app_context():
        entries = list(get_db().audit.find({"record_id": rec["_id"]}).sort("at", 1))
    assert [e["action"] for e in entries] == ["created", "updated"]
    assert all(e["username"] == "editor1" and e["number"] == rec["number"] for e in entries)
    assert entries[0]["title"] == "Card auth failing"
    assert entries[1]["changes"] == [{"key": "status", "label": "Status", "old": "Open",
                                      "new": "Resolved"}]


def test_save_without_changes_is_not_audited(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    rec = _record(app)
    url = "/s/incident/r/%s" % rec["_id"]
    post(client, url, {"severity": "p1", "status": "open", "title": "Card auth failing",
                       "ref_type": "jira", "detected_at": "2026-12-16T09:30"}, page=url,
         content_type="multipart/form-data")
    with app.app_context():
        assert get_db().audit.count_documents({"action": "updated"}) == 0


def test_notifications_reach_other_users_grouped_and_mark_read(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    _create(client, title="Second incident")
    first = _record(app, **{"data.title": "Card auth failing"})

    viewer = app.test_client()
    login(viewer, "viewer1", "Viewer#2026x")
    html = viewer.get("/m/list-incident").get_data(as_text=True)
    assert 'data-bell-badge>2<' in html
    assert first["number"] in html and "Second incident" in html
    # The editor who did the work isn't notified.
    assert "data-bell-badge hidden>" in client.get("/m/list-incident").get_data(as_text=True)

    # Clicking a notification opens the record and marks that group read.
    resp = viewer.get("/notifications/open/%s" % first["_id"])
    assert resp.status_code == 302 and "mode=view" in resp.headers["Location"]
    assert 'data-bell-badge>1<' in viewer.get("/m/list-incident").get_data(as_text=True)

    post(viewer, "/notifications/read-all", page="/notifications")
    assert "data-bell-badge hidden>" in viewer.get("/m/list-incident").get_data(as_text=True)
    assert "Second incident" in viewer.get("/notifications").get_data(as_text=True)


def test_viewing_record_marks_its_notifications_read(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    rec = _record(app)
    viewer = app.test_client()
    login(viewer, "viewer1", "Viewer#2026x")
    viewer.get("/s/incident/r/%s?mode=view" % rec["_id"])
    assert "data-bell-badge hidden>" in viewer.get("/").get_data(as_text=True)


def test_deleted_record_notification_goes_to_audit_trail(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    rec = _record(app)
    with app.app_context():  # deleted outside the portal (records cannot be deleted in it)
        get_db().records.update_one({"_id": rec["_id"]}, {"$set": {"deleted": True}})
    viewer = app.test_client()
    login(viewer, "viewer1", "Viewer#2026x")
    resp = viewer.get("/notifications/open/%s" % rec["_id"])
    assert "/audit" in resp.headers["Location"]


def test_audit_trail_search_by_date_user_and_text(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    _create(client, title="Old outage")
    with app.app_context():
        old = get_db().records.find_one({"data.title": "Old outage"})
        get_db().audit.update_many({"record_id": old["_id"]}, {"$set": {
            "at": datetime(2026, 1, 10, 8, 0, tzinfo=timezone.utc)}})
    viewer = app.test_client()
    login(viewer, "viewer1", "Viewer#2026x")
    page = viewer.get("/audit").get_data(as_text=True)
    assert "2 entries" in page and "editor1" in page
    jan = viewer.get("/audit?from=2026-01-01&to=2026-01-31").get_data(as_text=True)
    assert "1 entry" in jan and old["number"] in jan
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert "1 entry" in viewer.get("/audit?from=%s&to=%s" % (today, today)).get_data(as_text=True)
    # text searches cover the last 6 months unless dates are picked
    recent = viewer.get("/audit?q=Old+outage").get_data(as_text=True)
    assert "No audit entries" in recent and "last 6 months" in recent
    assert "1 entry" in viewer.get("/audit?q=Old+outage&from=2026-01-01").get_data(as_text=True)
    assert "0 entries" in viewer.get("/audit?user=viewer1").get_data(as_text=True)
    assert "2 entries" in viewer.get("/audit?user=editor1").get_data(as_text=True)
    assert "Dates must look like" in viewer.get("/audit?from=31-12-2026").get_data(as_text=True)


def test_top_bar_and_audit_link_on_every_page(client):
    login(client, "viewer1", "Viewer#2026x")
    html = client.get("/").get_data(as_text=True)
    assert 'class="topbar"' in html and "Sign out" in html and "Audit Trail" in html
    assert 'href="/audit"' in html and 'aria-label="Notifications' in html


def test_cleanup_also_clears_audit(app, seeded, client):
    from pulse.cli import cleanup_test_data

    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        cleanup_test_data(get_db(), app.config["UPLOAD_PATH"])
        assert get_db().audit.count_documents({}) == 0
        assert get_db().notifications.count_documents({}) == 0
