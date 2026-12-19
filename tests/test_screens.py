import pytest

from pulse.db import get_db
from pulse.screens import SchemaError, ScreenRepository

from .conftest import change_admin_password, post


def _screen(app):
    with app.app_context():
        repo = ScreenRepository(get_db())
        return repo, repo.create("Incident", "Incident")


def test_tabs_add_rename_move_delete(app):
    with app.app_context():
        repo = ScreenRepository(get_db())
        s = repo.create("Incident", "Incident")
        t2 = repo.add_tab(s, "Timeline", "t")
        repo.rename_tab(s, t2["id"], "Timeline & SLAs")
        repo.move_tab(s, t2["id"], -1)
        s = repo.get(s["_id"])
        assert [t["name"] for t in repo.tabs(s)] == ["Timeline & SLAs", "General Information"]
        repo.delete_tab(s, t2["id"])
        assert len(repo.get(s["_id"])["tabs"]) == 1
        with pytest.raises(SchemaError):
            repo.delete_tab(s, s["tabs"][0]["id"])


def test_fields_order_required_archive(app):
    with app.app_context():
        repo = ScreenRepository(get_db())
        s = repo.create("Incident", "Incident")
        tab = s["tabs"][0]["id"]
        a = repo.save_field(s, {"tab_id": tab, "label": "Severity", "control": "dropdown",
                                "options": [{"value": "p1", "label": "P1", "active": True}]})
        b = repo.save_field(s, {"tab_id": tab, "label": "Ref No", "control": "text"})
        assert b["key"] == "ref_no" and b["max_char"] == 255
        repo.move_field(s, b["id"], -1)
        assert [f["label"] for f in repo.fields(s, tab)] == ["Ref No", "Severity"]
        repo.set_field_flag(s, a["id"], "required", True)
        assert repo.field(s, a["id"])["required"] is True
        repo.set_field_flag(s, a["id"], "active", False)
        assert [f["label"] for f in repo.fields(s, tab)] == ["Ref No"]
        with pytest.raises(SchemaError):
            repo.delete_tab(s, tab)  # still has an active field


def test_field_key_rules(app):
    with app.app_context():
        repo = ScreenRepository(get_db())
        s = repo.create("Incident", "Incident")
        tab = s["tabs"][0]["id"]
        repo.save_field(s, {"tab_id": tab, "label": "Title", "control": "text"})
        with pytest.raises(SchemaError):
            repo.save_field(s, {"tab_id": tab, "label": "Title", "control": "text"})
        with pytest.raises(SchemaError):
            repo.save_field(s, {"tab_id": tab, "label": "x", "key": "1bad", "control": "text"})
        with pytest.raises(SchemaError):
            repo.save_field(s, {"tab_id": tab, "label": "Sev", "control": "dropdown", "options": []})
        f = repo.save_field(s, {"tab_id": tab, "label": "Title", "key": "title2", "control": "text"})
        # Keys don't change on edit.
        edited = repo.save_field(s, {"tab_id": tab, "label": "Renamed", "key": "zzz",
                                     "control": "text"}, f["id"])
        assert edited["key"] == "title2" and edited["label"] == "Renamed"


def test_builder_pages_and_field_form_post(app, client, seeded):
    change_admin_password(client)
    sid = str(seeded["_id"])
    html = client.get("/admin/screens/%s" % sid).get_data(as_text=True)
    assert "General Information" in html and "Severity" in html
    tab = seeded["tabs"][1]["id"]
    resp = post(client, "/admin/screens/%s/fields/new" % sid, {
        "tab_id": tab, "label": "Region", "control": "radio",
        "option_label": ["EMEA", "APAC"], "option_value": ["", ""], "option_active": ["1", "1"],
        "required": "1", "show_in_list": "1"}, page="/admin/screens/%s" % sid)
    assert resp.status_code == 302
    with app.app_context():
        s = ScreenRepository(get_db()).get(sid)
        region = next(f for f in s["fields"] if f["key"] == "region")
    assert [o["value"] for o in region["options"]] == ["emea", "apac"]
    assert region["required"] and region["show_in_list"]
    assert client.get("/admin/screens/%s/fields/%s" % (sid, region["id"])).status_code == 200
    assert client.get("/admin/screens/%s/preview" % sid).status_code == 200
