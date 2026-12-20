"""Portal Management in tabs: one sidebar item, area tabs + page pills, new cross-screen pages."""
from pulse.db import get_db
from pulse.screens import ScreenRepository
from pulse.users import UserRepository

from .conftest import change_admin_password, post


def test_tabs_pills_and_single_sidebar_item(seeded, client):
    change_admin_password(client)
    html = client.get("/admin/users").get_data(as_text=True)
    assert html.count("pm-tab ") == 6 and "Menu permissions" in html and "Tool access by role" in html
    assert 'nav-sec" data-remember="nav-admin"' not in html
    assert "Removed fields" in client.get("/admin/fields").get_data(as_text=True)
    assert "Ledger per ticket type" in client.get("/admin/menus").get_data(as_text=True)
    sid = client.get("/admin/screens").get_data(as_text=True)
    assert "Email templates" in sid and "List columns" in sid


def test_add_user_page_and_search(seeded, client, app):
    change_admin_password(client)
    post(client, "/admin/users/new", {"username": "newbie", "display_name": "New Bie", "role": "editor",
                                      "password": "Temp#2026pass"}, page="/admin/users/new")
    with app.app_context():
        assert UserRepository(get_db()).find_by_username("newbie")
    html = client.get("/admin/users?q=bie").get_data(as_text=True)
    assert "newbie" in html and "viewer1" not in html
    bad = post(client, "/admin/users/new", {"username": "", "role": "editor", "password": "x"}, page="/admin/users/new")
    assert bad.status_code == 200 and "Add user" in bad.get_data(as_text=True)


def test_menu_permissions_keep_dashboards(seeded, client, app):
    change_admin_password(client)
    with app.app_context():
        u = UserRepository(get_db()).find_by_username("editor1")
        UserRepository(get_db()).set_dashboard_off(u, ["entities"], u)
        uid = u.id
    post(client, "/admin/access", {}, page="/admin/access")
    with app.app_context():
        assert get_db().users.find_one({"username": "editor1"})["dashboard_off"] == ["entities"]
    html = client.get("/admin/users/%s" % uid).get_data(as_text=True)
    assert "Menu permissions" in html and "Dashboards" in html and "Reset password" in html


def test_ledgers_page_saves(seeded, client, app):
    change_admin_password(client)
    with app.app_context():
        db = get_db()
        parent = db.menus.find_one({"parent_id": None})
        lst = db.menus.find_one({"parent_id": parent["_id"], "view": "list"})
    post(client, "/admin/menus/ledgers", {"ledger_%s" % parent["_id"]: str(lst["_id"])}, page="/admin/menus/ledgers")
    with app.app_context():
        assert get_db().menus.find_one({"_id": parent["_id"]})["ledger_id"] == lst["_id"]


def test_fields_flags_and_removed(seeded, client, app):
    change_admin_password(client)
    html = client.get("/admin/fields?q=severity").get_data(as_text=True)
    assert "severity" in html and "detected_at" not in html
    with app.app_context():
        s = ScreenRepository(get_db()).by_slug("incident")
        f = next(x for x in s["fields"] if x["key"] == "title")
    flag_url = "/admin/screens/%s/fields/%s/flag" % (s["_id"], f["id"])
    r = post(client, flag_url, {"flag": "in_email", "value": "1", "back": "/admin/fields/flags?q=title"}, page="/admin/fields/flags")
    assert r.headers["Location"].endswith("/admin/fields/flags?q=title")
    r = post(client, flag_url, {"flag": "active", "value": "0", "back": "//evil.example"}, page="/admin/fields/flags")
    assert "/admin/screens/" in r.headers["Location"]
    assert "title" in client.get("/admin/fields/removed").get_data(as_text=True)
    post(client, flag_url, {"flag": "active", "value": "1", "back": "/admin/fields/removed"}, page="/admin/fields/removed")
    with app.app_context():
        f = next(x for x in ScreenRepository(get_db()).by_slug("incident")["fields"] if x["key"] == "title")
        assert f["active"] and f["in_email"]
    assert "Edit template" in client.get("/admin/screens/email-templates").get_data(as_text=True)
    assert "Open list" in client.get("/admin/screens/list-columns").get_data(as_text=True)
