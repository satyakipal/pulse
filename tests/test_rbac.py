import pytest

from .conftest import ADMIN_PW, csrf_from, login

OPERATIONAL = ["dashboard", "customer-tickets", "issuer-tickets", "service-provider-tickets",
               "operation-hsm", "operation-database", "change-requests"]


@pytest.mark.parametrize("username,password", [("viewer1", "Viewer#2026x"),
                                               ("editor1", "Editor#2026x")])
def test_viewer_and_editor_see_modules_but_not_admin(client, username, password):
    login(client, username, password)
    for slug in OPERATIONAL:
        assert client.get("/m/%s" % slug).status_code == 200
    assert client.get("/admin/").status_code == 403
    html = client.get("/m/dashboard").get_data(as_text=True)
    assert 'href="/admin/"' not in html
    assert "Customer Tickets" in html


def test_super_admin_sees_portal_management(client):
    login(client, "admin", ADMIN_PW)
    page = client.get("/account/password").get_data(as_text=True)
    client.post("/account/password", data={
        "csrf_token": csrf_from(page), "current_password": ADMIN_PW,
        "new_password": "NewAdmin#2026", "confirm_password": "NewAdmin#2026"})
    html = client.get("/m/dashboard").get_data(as_text=True)
    assert 'href="/admin/"' in html
    assert "Super Admin" in html
    assert client.get("/admin/").status_code == 200


def test_unknown_module_404(client):
    login(client, "viewer1", "Viewer#2026x")
    assert client.get("/m/nope").status_code == 404
    # Portal Management is not reachable through the generic module route.
    assert client.get("/m/portal-management").status_code == 404


def test_password_change_ends_other_sessions(app):
    a, b = app.test_client(), app.test_client()
    login(a, "editor1", "Editor#2026x")
    login(b, "editor1", "Editor#2026x")
    page = a.get("/account/password").get_data(as_text=True)
    a.post("/account/password", data={
        "csrf_token": csrf_from(page), "current_password": "Editor#2026x",
        "new_password": "Editor#2027y", "confirm_password": "Editor#2027y"})
    assert a.get("/m/dashboard").status_code == 200
    assert b.get("/m/dashboard").status_code == 302


def test_healthz(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
