"""Round 8: delete removed fields permanently; table text wraps."""
import io

from pulse.db import get_db
from pulse.screens import ScreenRepository

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def test_purge_removed_field(seeded, client, app):
    login(client, *EDITOR)
    _create(client, ref_no="JIRA-9", rca_document=(io.BytesIO(b"%PDF x"), "rca.pdf"))
    post(client, "/logout", page="/")
    change_admin_password(client)
    sid = str(seeded["_id"])
    page = "/admin/screens/%s" % sid
    with app.app_context():
        s = ScreenRepository(get_db()).get(sid)
    ref = next(f for f in s["fields"] if f["key"] == "ref_no")
    rca = next(f for f in s["fields"] if f["key"] == "rca_document")
    # An active field can't be purged.
    post(client, "/admin/screens/%s/fields/%s/purge" % (sid, ref["id"]), {}, page=page)
    with app.app_context():
        assert any(f["key"] == "ref_no" for f in ScreenRepository(get_db()).get(sid)["fields"])
    for f in (ref, rca):
        post(client, "/admin/screens/%s/fields/%s/flag" % (sid, f["id"]),
             {"flag": "active", "value": "0"}, page=page)
    html = client.get(page + "?tab=" + ref["tab_id"]).get_data(as_text=True)
    assert "Delete permanently" in html
    with app.app_context():
        rec = get_db().records.find_one()
        path = app.config["UPLOAD_PATH"] + "/" + rec["data"]["rca_document"]["path"]
    import os
    assert os.path.isfile(path)
    for f in (ref, rca):
        resp = post(client, "/admin/screens/%s/fields/%s/purge" % (sid, f["id"]), {}, page=page)
        assert resp.status_code == 302
    with app.app_context():
        keys = [f["key"] for f in ScreenRepository(get_db()).get(sid)["fields"]]
        rec = get_db().records.find_one()
    assert "ref_no" not in keys and "rca_document" not in keys
    assert "ref_no" not in rec["data"] and "rca_document" not in rec["data"]
    assert not os.path.isfile(path)
    # The key can be used again.
    resp = post(client, "/admin/screens/%s/fields/new" % sid, {
        "tab_id": ref["tab_id"], "label": "Ref No", "key": "ref_no", "control": "text"}, page=page)
    assert resp.status_code == 302


def test_table_cells_wrap(client):
    css = client.get("/static/css/theme.css").get_data(as_text=True)
    assert ".table td.wrap, .table td.fit, .table td.changes, .grid-table td, .mini-table td { white-space: normal; }" in css
    assert ".grid-table-t th.grid-t-label { white-space: normal;" in css
