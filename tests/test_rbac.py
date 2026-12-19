import pytest

from .conftest import change_admin_password, login


@pytest.mark.parametrize("username,password", [("viewer1", "Viewer#2026x"),
                                               ("editor1", "Editor#2026x")])
def test_viewer_and_editor_cannot_reach_portal_management(client, username, password):
    login(client, username, password)
    assert client.get("/").status_code == 200
    for url in ("/admin/", "/admin/menus", "/admin/screens", "/admin/menus/new"):
        assert client.get(url).status_code == 403
    assert 'href="/admin/users"' not in client.get("/").get_data(as_text=True)


def test_super_admin_sees_portal_management(client):
    change_admin_password(client)
    html = client.get("/").get_data(as_text=True)
    assert 'href="/admin/users"' in html and "Portal Management" in html
    assert "Super Admin" in html
    assert client.get("/admin/").headers["Location"].endswith("/admin/users")
    for url in ("/admin/users", "/admin/users/new", "/admin/access", "/admin/access/dashboards",
                "/admin/users/tool-access", "/admin/menus", "/admin/menus/ledgers", "/admin/screens",
                "/admin/screens/email-templates", "/admin/screens/list-columns", "/admin/fields",
                "/admin/fields/flags", "/admin/fields/removed"):
        assert client.get(url).status_code == 200, url


def test_no_preset_menus(client):
    change_admin_password(client)
    html = client.get("/").get_data(as_text=True)
    assert "No menus yet" in html
    assert "Customer Tickets" not in html


def test_unknown_menu_404(client):
    login(client, "viewer1", "Viewer#2026x")
    assert client.get("/m/nope").status_code == 404


def test_password_change_ends_other_sessions(app):
    from .conftest import csrf_from

    a, b = app.test_client(), app.test_client()
    login(a, "editor1", "Editor#2026x")
    login(b, "editor1", "Editor#2026x")
    page = a.get("/account/password").get_data(as_text=True)
    a.post("/account/password", data={
        "csrf_token": csrf_from(page), "current_password": "Editor#2026x",
        "new_password": "Editor#2027y", "confirm_password": "Editor#2027y"})
    assert a.get("/").status_code == 200
    assert b.get("/").status_code == 302


def test_healthz(client):
    assert client.get("/healthz").status_code == 200
