"""Round 4: branding, global search, record owners and My records."""
import io

from openpyxl import load_workbook

from pulse.db import get_db

from .conftest import login, post
from .test_records import EDITOR, _create


def _records(app):
    with app.app_context():
        return list(get_db().records.find().sort("created_at", 1))


def test_login_page_branding(client):
    html = client.get("/login").get_data(as_text=True)
    assert "Never miss a beat" in html and "pulse-mark.png" in html and "pulse-loader" in html
    assert "Incident &amp; Issue Tracking" not in html


def test_owner_defaults_to_creator_and_can_change(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    rec = _records(app)[0]
    assert rec["owner"] == "editor1"
    url = "/s/incident/r/%s" % rec["_id"]
    html = client.get(url).get_data(as_text=True)
    assert 'name="_owner"' in html and "viewer1" in html
    data = {"severity": "p1", "status": "open", "title": "Card auth failing",
            "detected_at": "2026-12-16T09:30", "ref_type": "jira", "_owner": "viewer1"}
    resp = post(client, url, data, page=url, content_type="multipart/form-data")
    assert resp.status_code == 302
    assert _records(app)[0]["owner"] == "viewer1"
    with app.app_context():
        entry = get_db().audit.find_one({"action": "updated"})
    assert any(c["label"] == "Owner" for c in entry["changes"])
    # An unknown owner is ignored.
    data["_owner"] = "nobody"
    post(client, url, data, page=url, content_type="multipart/form-data")
    assert _records(app)[0]["owner"] == "viewer1"


def test_create_with_other_owner(seeded, client, app):
    login(client, *EDITOR)
    _create(client, _owner="viewer1")
    assert _records(app)[0]["owner"] == "viewer1"


def test_my_records_filters_and_export(seeded, client, app):
    login(client, *EDITOR)
    _create(client, title="Mine open")
    _create(client, title="Mine resolved", status="resolved")
    _create(client, title="Theirs", _owner="viewer1")
    html = client.get("/my").get_data(as_text=True)
    assert "Mine open" in html and "Mine resolved" in html and "Theirs" not in html
    html = client.get("/my?status=resolved").get_data(as_text=True)
    assert "Mine resolved" in html and "Mine open" not in html
    html = client.get("/my?cfrom=2020-01-01&cto=2020-01-02").get_data(as_text=True)
    assert "Mine open" not in html and "No matches" in html
    resp = client.get("/my/export.xlsx?range=all&status=open")
    rows = list(load_workbook(io.BytesIO(resp.data)).active.iter_rows(values_only=True))
    titles = [r[2] for r in rows if r and len(r) > 2]
    assert "Mine open" in titles and "Mine resolved" not in titles
    # Records from before owners existed belong to their creator.
    with app.app_context():
        get_db().records.update_one({"data.title": "Mine open"}, {"$unset": {"owner": ""}})
    assert "Mine open" in client.get("/my").get_data(as_text=True)


def test_global_search(seeded, client, app):
    login(client, *EDITOR)
    _create(client, title="Card auth failing", ref_no="JIRA-42")
    _create(client, title="HSM latency", comment_text="vendor bridge opened")
    recs = _records(app)
    client.get("/")  # clear flash messages
    html = client.get("/search?q=jira-42").get_data(as_text=True)
    assert str(recs[0]["_id"]) in html and str(recs[1]["_id"]) not in html
    html = client.get("/search?q=bridge").get_data(as_text=True)
    assert str(recs[1]["_id"]) in html and "Comment" in html
    html = client.get("/search?q=IM-").get_data(as_text=True)
    assert "1–2 of 2 results" in html
    # An exact record number opens the record.
    resp = client.get("/search?q=%s" % recs[0]["number"].lower())
    assert resp.status_code == 302 and str(recs[0]["_id"]) in resp.headers["Location"]
    # Search box sits in the top bar on every page.
    assert 'class="global-search"' in client.get("/").get_data(as_text=True)
