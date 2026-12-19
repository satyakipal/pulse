"""Round 7: tab navigation fix, multi-select dropdown, transpose, multiple files."""
import io
import os

from pulse.db import get_db
from pulse.screens import ScreenRepository

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def _add(client, seeded, **values):
    sid = str(seeded["_id"])
    data = {"tab_id": seeded["tabs"][0]["id"]}
    data.update(values)
    resp = post(client, "/admin/screens/%s/fields/new" % sid, data, page="/admin/screens/%s" % sid)
    assert resp.status_code == 302, resp.get_data(as_text=True)


def _setup(client, app, seeded):
    change_admin_password(client)
    _add(client, seeded, label="Regions", control="multidropdown", show_in_list="1", searchable="1",
         option_label=["EMEA", "APAC", "AMER"], option_value=["", "", ""], option_active=["1", "1", "1"])
    _add(client, seeded, label="Inbound", control="table", transpose="1", show_in_list="1", fit="1",
         col_label=["Host", "Port", "Zones"], col_key=["", "", ""],
         col_type=["text", "integer", "multidropdown"], col_options=["", "", "A, B"],
         col_required=["1", "0", "0"])
    _add(client, seeded, label="Evidence", control="file", multiple="1")
    post(client, "/logout", page="/")
    with app.app_context():
        return ScreenRepository(get_db()).get(seeded["_id"])


def test_tab_buttons_not_confused_with_tables(seeded, client, app):
    _setup(client, app, seeded)
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    assert "data-grid-next=" in html and ' data-next="' not in html.replace("data-next>", "")
    js = client.get("/static/js/app.js").get_data(as_text=True)
    assert '.form-foot [data-next]' in js


def test_field_flags(seeded, client, app):
    s = _setup(client, app, seeded)
    by_key = {f["key"]: f for f in s["fields"]}
    assert by_key["regions"]["control"] == "multidropdown" and by_key["regions"]["data_type"] == "list"
    assert by_key["inbound"]["transpose"] and by_key["inbound"]["columns"][2]["control"] == "multidropdown"
    assert by_key["evidence"]["multiple"]


def test_multidropdown_transposed_table_and_multiple_files(seeded, client, app):
    _setup(client, app, seeded)
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    assert "data-ms-dd" in html and "data-grid-t" in html and 'name="evidence" multiple' in html
    assert 'name="inbound____IDX____host"' in html  # new-entry template names
    resp = _create(client, regions=["apac", "emea"],
                   evidence=[(io.BytesIO(b"one"), "a.log"), (io.BytesIO(b"two"), "b.log")],
                   **{"inbound__0__row": "1", "inbound__0__host": "gw1", "inbound__0__port": "443",
                      "inbound__0__zones": ["a", "b"],
                      "inbound__1__row": "1", "inbound__1__host": "gw2"})
    assert resp.status_code == 302, resp.get_data(as_text=True)
    with app.app_context():
        rec = get_db().records.find_one()
    assert rec["data"]["regions"] == ["emea", "apac"]
    assert [r["host"] for r in rec["data"]["inbound"]] == ["gw1", "gw2"]
    assert rec["data"]["inbound"][0]["zones"] == ["a", "b"]
    files = rec["data"]["evidence"]
    assert len(files) == 2 and files[0]["stored_name"] != files[1]["stored_name"]
    url = "/s/incident/r/%s" % rec["_id"]
    assert client.get(url + "/file/evidence?i=1").data == b"two"
    # Add a third file and remove the first.
    data = {"severity": "p1", "status": "open", "title": "Card auth failing",
            "detected_at": "2026-12-16T09:30", "ref_type": "jira",
            "evidence__remove": files[0]["path"], "evidence": (io.BytesIO(b"three"), "c.log"),
            "inbound__0__row": "1", "inbound__0__host": "gw1"}
    resp = post(client, url, data, page=url, content_type="multipart/form-data")
    assert resp.status_code == 302, resp.get_data(as_text=True)
    with app.app_context():
        rec = get_db().records.find_one()
    assert [m["original_name"] for m in rec["data"]["evidence"]] == ["b.log", "c.log"]
    # List shows the transposed mini table; zip has both files.
    client.get("/")
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "<th>Host</th><td>gw1</td>" in html and ">APAC<" in html
    assert client.get(url + "/files.zip").status_code == 200
    assert client.get(url + "/report.pdf").status_code == 200


def test_nav_parent_bold_and_table_borders(seeded, client):
    login(client, *EDITOR)
    css = client.get("/static/css/theme.css").get_data(as_text=True)
    assert ".nav-group > summary .nav-text { font-weight: 600; }" in css
    assert ".table th { text-align: center; font-weight: 600;" in css
