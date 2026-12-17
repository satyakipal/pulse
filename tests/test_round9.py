"""Round 9: audit refs, live notifications, column chooser, titled form tables."""
import io
import json

from openpyxl import load_workbook

from pulse.db import get_db

from .conftest import change_admin_password, csrf_from, login, post
from .test_records import EDITOR, _create
from .test_round5 import _add_fields


def test_audit_shows_ref_id_and_type(seeded, client, app):
    login(client, *EDITOR)
    _create(client, ref_no="CRC0005492", ref_type="servicenow")
    with app.app_context():
        entry = get_db().audit.find_one()
    assert entry["ref_id"] == "CRC0005492" and entry["ref_type"] == "ServiceNow"
    html = client.get("/audit").get_data(as_text=True)
    assert "Ref ID</span> CRC0005492" in html and "Ref Type</span> ServiceNow" in html
    assert "CRC0005492" in client.get("/audit?q=CRC000549").get_data(as_text=True)
    # Entries logged before refs were recorded are filled from the record.
    with app.app_context():
        get_db().audit.update_many({}, {"$unset": {"ref_id": "", "ref_type": ""}})
    assert "Ref ID</span> CRC0005492" in client.get("/audit").get_data(as_text=True)
    resp = client.get("/audit/export.xlsx?range=all")
    ws = load_workbook(io.BytesIO(resp.data)).active
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    head = next(r for r in rows if r and r[0] and str(r[0]).startswith("Date"))
    assert head[5:7] == ["Ref ID", "Ref Type"]
    assert rows[-1][5:7] == ["CRC0005492", "ServiceNow"]


def test_live_notifications(seeded, client, app):
    login(client, *EDITOR)
    other = app.test_client()
    change_admin_password(other)
    data = other.get("/notifications/live?next=/audit").get_json()
    assert data["count"] == 0 and "all caught up" in data["html"]
    _create(client, ref_no="JIRA-77")
    resp = other.get("/notifications/live?next=/audit")
    assert resp.headers["Cache-Control"] == "no-store"
    data = resp.get_json()
    assert data["count"] == 1 and "Mark all as read" in data["html"] and 'value="/audit"' in data["html"]
    html = other.get("/").get_data(as_text=True)
    assert "data-notif-live=" in html and "data-notif-body" in html


def _save_cols(client, body, page="/"):
    token = csrf_from(client.get(page).get_data(as_text=True))
    return client.post("/prefs/columns", data=json.dumps(body), content_type="application/json",
                       headers={"X-CSRFToken": token})


def test_column_chooser(seeded, client, app):
    """Only a Super Admin chooses columns; the choice applies to every user."""
    from flask.testing import FlaskClient

    login(client, *EDITOR)
    _create(client, ref_no="JIRA-5", title="Card auth failing")
    sid = str(seeded["_id"])
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert 'data-col-picker=' not in html  # editors don't get the chooser
    assert _save_cols(client, {"table": "list:" + sid, "columns": ["ref_type"]}).status_code == 403
    admin = app.test_client()
    change_admin_password(admin)
    html = admin.get("/m/list-incident").get_data(as_text=True)
    assert 'data-col-picker="list:%s"' % sid in html
    # Every field can be added; ones not in the admin's list start hidden.
    assert '<th class=" col-off" data-col="ref_type">' in html
    assert 'data-col="ref_no">' in html and 'data-col="ref_no" col-off' not in html
    assert _save_cols(admin, {"table": "list:" + sid, "columns": ["ref_type", "title"]}).status_code == 200
    for c in (admin, client):  # the admin's choice shows for everyone
        html = c.get("/m/list-incident").get_data(as_text=True)
        assert '<th class="" data-col="ref_type">' in html
        assert '<th class=" col-off" data-col="ref_no">' in html
    assert 'value="ref_type" checked' in admin.get("/m/list-incident").get_data(as_text=True)
    with app.app_context():
        doc = get_db().settings.find_one({"_id": "list_columns"})
    assert doc["tables"]["list:" + sid] == ["ref_type", "title"]
    assert _save_cols(admin, {"table": "list:" + sid, "reset": True}).status_code == 200
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert '<th class=" col-off" data-col="ref_type">' in html
    # Without a CSRF token the save is refused.
    resp = admin.post("/prefs/columns", data=json.dumps({"table": "my", "columns": []}),
                      content_type="application/json")
    assert resp.status_code in (400, 403)
    # Other list tables get a chooser too.
    for url, name in (("/audit", "audit"), ("/search?q=JIRA-5", "search")):
        page = admin.get(url).get_data(as_text=True)
        assert 'data-col-picker="%s"' % name in page and 'data-cols="%s"' % name in page
    page = client.get("/my").get_data(as_text=True)
    assert 'data-cols="my"' in page and "data-col-picker" not in page


def test_form_tables_have_titles(seeded, client, app):
    _add_fields(client, app, seeded)
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    assert '<div class="grid-title">Action Items' in html
    css = client.get("/static/css/theme.css").get_data(as_text=True)
    assert ".ff-table > .grid-title {" in css and ".ff-table { border:" in css
