"""Round 6: user field type, menu-level access per user."""
from pulse.db import get_db
from pulse.screens import ScreenRepository
from pulse.users import UserRepository

from .conftest import change_admin_password, csrf_from, login, post
from .test_records import EDITOR, _create

VIEWER_LOGIN = ("viewer1", "Viewer#2026x")


def _add_user_field(client, app, seeded):
    change_admin_password(client)
    sid = str(seeded["_id"])
    resp = post(client, "/admin/screens/%s/fields/new" % sid, {
        "tab_id": seeded["tabs"][0]["id"], "label": "Incident Manager", "control": "user",
        "show_in_list": "1", "searchable": "1"}, page="/admin/screens/%s" % sid)
    assert resp.status_code == 302, resp.get_data(as_text=True)
    post(client, "/logout", page="/")


def _parent_id(app):
    with app.app_context():
        return str(get_db().menus.find_one({"parent_id": None})["_id"])


def _set_access(app, username, level):
    with app.app_context():
        repo = UserRepository(get_db())
        u = repo.find_by_username(username)
        get_db().users.update_one({"_id": u.doc["_id"]},
                                  {"$set": {"menu_access": {_parent_id(app): level}}})


def test_user_field(seeded, client, app):
    _add_user_field(client, app, seeded)
    with app.app_context():
        get_db().users.update_one({"username": "viewer1"}, {"$set": {"display_name": "Vera Viewer"}})
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    assert 'name="incident_manager"' in html and "Vera Viewer (viewer1)" in html
    assert _create(client, incident_manager="nobody").status_code == 200  # unknown user refused
    assert _create(client, incident_manager="viewer1").status_code == 302
    with app.app_context():
        rec = get_db().records.find_one()
    assert rec["data"]["incident_manager"] == "viewer1"
    client.get("/")
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "Vera Viewer" in html and 'name="incident_manager"' in html  # list filter by user
    assert "Vera Viewer" in client.get("/m/list-incident?q=vera").get_data(as_text=True)
    assert "Vera Viewer" in client.get("/m/list-incident?incident_manager=viewer1").get_data(as_text=True)


def test_no_access_hides_menu_and_records(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        rec = get_db().records.find_one()
    post(client, "/logout", page="/")
    _set_access(app, "editor1", "none")
    login(client, *EDITOR)
    html = client.get("/").get_data(as_text=True)
    assert "Incident Management" not in html
    assert client.get("/m/list-incident").status_code == 403
    assert client.get("/m/create-incident").status_code == 403
    assert client.get("/s/incident/r/%s" % rec["_id"]).status_code == 403
    assert client.get("/s/incident/r/%s/report.pdf" % rec["_id"]).status_code == 403
    assert rec["number"] not in client.get("/search?q=IM-").get_data(as_text=True)
    assert rec["number"] not in client.get("/audit").get_data(as_text=True)


def test_view_only_for_an_editor(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        rec = get_db().records.find_one()
    post(client, "/logout", page="/")
    _set_access(app, "editor1", "view")
    login(client, *EDITOR)
    assert client.get("/m/create-incident").status_code == 403
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert rec["number"] in html and 'title="Edit"' not in html and 'title="Delete"' not in html
    url = "/s/incident/r/%s" % rec["_id"]
    html = client.get(url).get_data(as_text=True)
    assert "Save Incident" not in html
    page = client.get("/m/list-incident").get_data(as_text=True)
    resp = client.post(url, data={"csrf_token": csrf_from(page), "title": "x"})
    assert resp.status_code == 403
    assert post(client, url + "/comment", {"comment_text": "hi"}, page=url).status_code == 403
    assert post(client, url + "/delete", {}, page=url).status_code in (403, 404, 405)


def test_edit_grant_for_a_viewer(seeded, client, app):
    _set_access(app, "viewer1", "edit")
    login(client, *VIEWER_LOGIN)
    assert client.get("/m/create-incident").status_code == 200
    assert _create(client).status_code == 302


def test_access_admin_pages(seeded, client, app):
    change_admin_password(client)
    html = client.get("/admin/access").get_data(as_text=True)
    assert "Menu permissions" in html and "viewer1" in html and "editor1" in html
    with app.app_context():
        uid = str(UserRepository(get_db()).find_by_username("viewer1").doc["_id"])
    pid = _parent_id(app)
    resp = post(client, "/admin/access", {"%s:access_%s" % (uid, pid): "none"}, page="/admin/access")
    assert resp.status_code == 302
    with app.app_context():
        assert get_db().users.find_one({"username": "viewer1"})["menu_access"] == {pid: "none"}
    resp = post(client, "/admin/users/%s" % uid, {"action": "menu_access", "access_%s" % pid: "edit"},
                page="/admin/users/%s" % uid)
    assert resp.status_code == 302
    with app.app_context():
        assert get_db().users.find_one({"username": "viewer1"})["menu_access"] == {pid: "edit"}
    # Notifications skip users with no access.
    _set_access(app, "viewer1", "none")
    post(client, "/logout", page="/")
    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        viewer = get_db().users.find_one({"username": "viewer1"})
        assert get_db().notifications.count_documents({"user_id": viewer["_id"]}) == 0
