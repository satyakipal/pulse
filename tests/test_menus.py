from pulse.db import get_db
from pulse.menus import MenuError, MenuRepository

from .conftest import change_admin_password, login, post


def test_admin_creates_parent_and_sub_menus(app, client):
    change_admin_password(client)
    resp = post(client, "/admin/menus/new", {"name": "Incident Management", "emoji": "🚨",
                                             "description": "Track P1 and P2"},
                page="/admin/menus/new")
    assert resp.status_code == 302
    with app.app_context():
        parent = MenuRepository(get_db()).by_slug("incident-management")
    assert parent["emoji"] == "🚨" and parent["parent_id"] is None

    resp = post(client, "/admin/menus/new", {"parent_id": str(parent["_id"]), "name": "Overview",
                                             "emoji": "📊", "view": "placeholder"},
                page="/admin/menus/new")
    assert resp.status_code == 302

    html = client.get("/").get_data(as_text=True)
    assert "Incident Management" in html and "🚨" in html
    assert client.get("/m/overview").status_code == 200
    assert client.get("/m/incident-management").status_code == 200


def test_create_view_requires_a_screen(app):
    with app.app_context():
        repo = MenuRepository(get_db())
        parent = repo.create("Ops", "⚙️")
        try:
            repo.create("New", parent_id=parent["_id"], view="create")
            assert False, "expected MenuError"
        except MenuError as exc:
            assert "screen" in str(exc)


def test_reorder_and_delete(app):
    with app.app_context():
        repo = MenuRepository(get_db())
        a, b = repo.create("Alpha"), repo.create("Beta")
        repo.move(repo.get(b["_id"]), -1)
        assert [m["name"] for m in repo.parents()] == ["Beta", "Alpha"]
        repo.create("Child", parent_id=a["_id"])
        try:
            repo.delete(repo.get(a["_id"]))
            assert False
        except MenuError:
            pass
        repo.delete(repo.get(b["_id"]))
        assert [m["name"] for m in repo.parents()] == ["Alpha"]


def test_hidden_menu_not_shown(app, client):
    with app.app_context():
        repo = MenuRepository(get_db())
        m = repo.create("Secret Ops", "🔐")
        repo.update(m, "Secret Ops", "🔐", "", active=False)
    login(client, "viewer1", "Viewer#2026x")
    assert "Secret Ops" not in client.get("/").get_data(as_text=True)
    assert client.get("/m/secret-ops").status_code == 404


def test_viewer_does_not_see_create_menu(seeded, client):
    login(client, "viewer1", "Viewer#2026x")
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "List Incident" in html
    assert 'href="/m/create-incident"' not in html
    assert client.get("/m/create-incident").status_code == 403


def test_sub_menu_opens_chosen_screen(app, client, seeded):
    """Round 1 bug: picking a screen for a sub menu must make it open that screen."""
    change_admin_password(client)
    with app.app_context():
        parent = MenuRepository(get_db()).create("p1", "🚨")
    sid = str(seeded["_id"])
    page = "/admin/menus/new?parent_id=%s" % parent["_id"]
    form = client.get(page).get_data(as_text=True)
    assert 'value="create:%s"' % sid in form and 'value="list:%s"' % sid in form
    post(client, "/admin/menus/new", {"parent_id": str(parent["_id"]), "name": "c1",
                                      "target": "create:%s" % sid}, page=page)
    html = client.get("/m/c1").get_data(as_text=True)
    assert "Save Incident" in html and "being built" not in html

    # Editing an existing placeholder sub menu to attach a screen also works.
    post(client, "/admin/menus/new", {"parent_id": str(parent["_id"]), "name": "c2",
                                      "target": "placeholder"}, page=page)
    with app.app_context():
        c2 = MenuRepository(get_db()).by_slug("c2")
    edit = "/admin/menus/%s/edit" % c2["_id"]
    post(client, edit, {"name": "c2", "target": "list:%s" % sid, "active": "1"}, page=edit)
    assert "Showing 0 Incidents" in client.get("/m/c2").get_data(as_text=True)
    assert 'selected>Incident · List' in client.get(edit).get_data(as_text=True)
