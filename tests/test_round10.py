"""Round 10: go-live reset, pasted option values, calculated fields, date picker assets."""
import io
from datetime import datetime

from pulse.cli import reset_for_golive
from pulse.db import get_db
from pulse.screens import ScreenRepository, parse_bulk

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def test_parse_bulk():
    assert parse_bulk('Fednet, ISSUER\nDDA,  fednet ,"Service Provider, UAE",,') == \
        ["Fednet", "ISSUER", "DDA", "Service Provider, UAE"]


def test_paste_values_into_options(seeded, client, app):
    change_admin_password(client)
    sid = str(seeded["_id"])
    page = "/admin/screens/%s" % sid
    f = next(x for x in seeded["fields"] if x["key"] == "category")
    data = {"tab_id": f["tab_id"], "label": f["label"], "control": "dropdown",
            "option_label": [o["label"] for o in f["options"]], "option_value": [o["value"] for o in f["options"]],
            "option_active": ["1"] * len(f["options"]), "option_color": [""] * len(f["options"]),
            "option_bulk": "Fednet, DDA\nNetwork, \"HSM, Primary\""}
    resp = post(client, "/admin/screens/%s/fields/%s" % (sid, f["id"]), data, page=page)
    assert resp.status_code == 302
    with app.app_context():
        opts = [o["label"] for o in ScreenRepository(get_db()).get(sid)["fields"] if False] or \
            [o["label"] for o in next(x for x in ScreenRepository(get_db()).get(sid)["fields"] if x["key"] == "category")["options"]]
    assert opts[-3:] == ["Fednet", "DDA", "HSM, Primary"] and opts.count("Network") == 1
    assert "Paste values" in client.get("/admin/screens/%s/fields/%s" % (sid, f["id"])).get_data(as_text=True)


def _add_calc(client, app, seeded, **extra):
    sid = str(seeded["_id"])
    page = "/admin/screens/%s" % sid
    tab = seeded["tabs"][0]["id"]
    for label in ("Affected Users", "Total Users"):
        assert post(client, "/admin/screens/%s/fields/new" % sid, {"tab_id": tab, "label": label, "control": "text",
                                                                    "data_type": "integer"}, page=page).status_code == 302
    values = {"tab_id": tab, "label": "Impact Ratio", "control": "calculated", "calc_a": "affected_users",
              "calc_op": "/", "calc_b": "total_users", "calc_decimals": "3", "show_in_list": "1"}
    values.update(extra)
    return post(client, "/admin/screens/%s/fields/new" % sid, values, page=page)


def test_calculated_field(seeded, client, app):
    change_admin_password(client)
    sid = str(seeded["_id"])
    page = "/admin/screens/%s" % sid
    assert _add_calc(client, app, seeded).status_code == 302
    # dates can only be subtracted
    bad = post(client, "/admin/screens/%s/fields/new" % sid, {
        "tab_id": seeded["tabs"][0]["id"], "label": "Bad", "control": "calculated", "calc_a": "detected_at",
        "calc_op": "+", "calc_b": "resolved_at"}, page=page)
    assert "Dates can only be subtracted" in bad.get_data(as_text=True)
    assert post(client, "/admin/screens/%s/fields/new" % sid, {
        "tab_id": seeded["tabs"][0]["id"], "label": "Time to Resolve", "control": "calculated",
        "calc_a": "resolved_at", "calc_op": "-", "calc_b": "detected_at", "calc_unit": "minutes"},
        page=page).status_code == 302
    post(client, "/logout", page="/")
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    assert 'data-calc-a="affected_users"' in html and 'data-calc-op="/"' in html
    _create(client, affected_users="3", total_users="8", resolved_at="2026-12-16T11:00",
            impact_ratio="999")  # a posted value is ignored
    with app.app_context():
        rec = get_db().records.find_one()
    assert rec["data"]["impact_ratio"] == 0.375
    assert rec["data"]["time_to_resolve"] == 90
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "0.375" in html


def test_reset_for_golive(seeded, client, app):
    login(client, *EDITOR)
    _create(client, ref_no="JIRA-1", rca_document=(io.BytesIO(b"%PDF x"), "rca.pdf"))
    with app.app_context():
        db = get_db()
        assert db.records.count_documents({}) == 1 and db.audit.count_documents({}) == 1
        counts = reset_for_golive(db, app.config["UPLOAD_PATH"])
        assert counts["records"] == 1 and db.records.count_documents({}) == 0
        assert db.counters.count_documents({}) == 0 and db.audit.count_documents({}) == 0
        assert db.screens.count_documents({}) == 1 and db.menus.count_documents({}) == 3
        assert db.users.count_documents({}) >= 2
        assert next(f for f in db.screens.find_one()["fields"] if f["key"] == "severity")["options"]
    _create(client, ref_no="JIRA-2")
    with app.app_context():
        assert get_db().records.find_one()["number"].endswith("-0001")
        counts = reset_for_golive(get_db(), app.config["UPLOAD_PATH"], clear_options=True)
        sev = next(f for f in get_db().screens.find_one()["fields"] if f["key"] == "severity")
    assert counts["option_lists_cleared"] >= 4 and sev["options"] == []


def test_reset_cli_prompt(seeded, app):
    runner = app.test_cli_runner()
    result = runner.invoke(args=["reset-for-golive"], input="n\n")
    assert "Cancelled; nothing deleted." in result.output and "Kept: users, menus, screens" in result.output


def test_date_picker_assets(client):
    assert client.get("/static/vendor/flatpickr/flatpickr.min.js").status_code == 200
    js = client.get("/static/js/app.js").get_data(as_text=True)
    assert 'dateFormat: withTime ? "Y-m-d\\\\TH:i" : "Y-m-d"' in js
