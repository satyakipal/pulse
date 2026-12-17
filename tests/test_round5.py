"""Round 5: multi-select and table fields, fit-to-cell, side bar toggle, team note."""
from pulse.db import get_db
from pulse.records import RecordRepository
from pulse.screens import ScreenRepository

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def _add_fields(client, app, seeded):
    """Add a multi-select and a table field through the field form, as a Super Admin would."""
    change_admin_password(client)
    sid = str(seeded["_id"])
    tab = seeded["tabs"][0]["id"]
    page = "/admin/screens/%s" % sid
    resp = post(client, "/admin/screens/%s/fields/new" % sid, {
        "tab_id": tab, "label": "Impacted Channels", "control": "multiselect",
        "option_label": ["ATM", "POS", "Online"], "option_value": ["", "", ""],
        "option_active": ["1", "1", "1"], "show_in_list": "1", "searchable": "1", "fit": "1"},
        page=page)
    assert resp.status_code == 302, resp.get_data(as_text=True)
    resp = post(client, "/admin/screens/%s/fields/new" % sid, {
        "tab_id": tab, "label": "Action Items", "control": "table", "show_in_list": "1",
        "searchable": "1", "fit": "1",
        "col_label": ["Action", "Due", "Teams", "Done"], "col_key": ["", "", "", ""],
        "col_type": ["text", "date", "multiselect", "checkbox"],
        "col_options": ["", "", "Network, DB, App", ""], "col_required": ["1", "0", "0", "0"]},
        page=page)
    assert resp.status_code == 302, resp.get_data(as_text=True)
    resp = post(client, "/admin/screens/%s/fields/new" % sid, {
        "tab_id": tab, "label": "Notes", "control": "textarea", "show_in_list": "1", "fit": "1"},
        page=page)
    assert resp.status_code == 302
    with app.app_context():
        s = ScreenRepository(get_db()).get(sid)
    post(client, "/logout", page="/")
    return s


def test_table_field_definition(seeded, client, app):
    s = _add_fields(client, app, seeded)
    table = next(f for f in s["fields"] if f["key"] == "action_items")
    assert [c["key"] for c in table["columns"]] == ["action", "due", "teams", "done"]
    assert [c["control"] for c in table["columns"]] == ["text", "date", "multiselect", "checkbox"]
    assert [o["value"] for o in table["columns"][2]["options"]] == ["network", "db", "app"]
    assert table["columns"][0]["required"] and table["fit"] and table["width"] == "full"
    multi = next(f for f in s["fields"] if f["key"] == "impacted_channels")
    assert multi["data_type"] == "list"


def test_create_with_multiselect_and_table(seeded, client, app):
    _add_fields(client, app, seeded)
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    assert 'name="action_items__0__row"' in html and "data-grid-template" in html
    assert 'name="impacted_channels" value="pos"' in html
    resp = _create(client, impacted_channels=["pos", "online"],
                   notes="Line one of a long description that should not be trimmed at all " * 3,
                   **{"action_items__0__row": "1", "action_items__0__action": "Patch HSM",
                      "action_items__0__due": "2026-12-20",
                      "action_items__0__teams": ["network", "app"], "action_items__0__done": "1",
                      "action_items__1__row": "1", "action_items__1__action": "",
                      "action_items__3__row": "1", "action_items__3__action": "Update runbook"})
    assert resp.status_code == 302, resp.get_data(as_text=True)
    with app.app_context():
        rec = get_db().records.find_one()
    assert rec["data"]["impacted_channels"] == ["pos", "online"]
    rows = rec["data"]["action_items"]
    assert len(rows) == 2  # the empty row is dropped
    assert rows[0]["action"] == "Patch HSM" and rows[0]["teams"] == ["network", "app"] and rows[0]["done"]
    assert rows[1]["action"] == "Update runbook" and rows[1]["done"] is False
    # Edit form shows the saved rows; list shows chips, the full text and a mini table.
    html = client.get("/s/incident/r/%s" % rec["_id"]).get_data(as_text=True)
    assert 'value="Patch HSM"' in html and 'name="action_items__1__action"' in html
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "mini-table" in html and "Patch HSM" in html and ">POS<" in html and ">Online<" in html
    assert ("Line one of a long description that should not be trimmed at all " * 3).strip() in html
    # Filter by a multi-select value, and search inside table cells.
    assert "Patch HSM" in client.get("/m/list-incident?impacted_channels=pos").get_data(as_text=True)
    assert "mini-table" not in client.get("/m/list-incident?impacted_channels=atm").get_data(as_text=True)
    assert "Patch HSM" in client.get("/m/list-incident?q=runbook").get_data(as_text=True)
    resp = client.get("/search?q=runbook")
    assert resp.status_code == 200 and str(rec["_id"]) in resp.get_data(as_text=True)
    # PDF and Excel include the new types.
    assert client.get("/s/incident/r/%s/report.pdf" % rec["_id"]).status_code == 200
    assert client.get("/m/list-incident/export.xlsx?range=all").status_code == 200


def test_table_validation(seeded, client, app):
    _add_fields(client, app, seeded)
    login(client, *EDITOR)
    resp = _create(client, **{"action_items__0__row": "1", "action_items__0__due": "2026-12-20"})
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200 and "Row 1: Action is required." in html
    assert 'value="2026-12-20"' in html  # entered values are kept
    resp = _create(client, impacted_channels=["bogus"])
    assert "Choose from the listed options." in resp.get_data(as_text=True)


def test_sidebar_toggle_and_team_note(seeded, client):
    login(client, *EDITOR)
    html = client.get("/").get_data(as_text=True)
    assert "data-sidebar-toggle" in html and "Maintained by DV OPS team" in html
