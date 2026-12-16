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
