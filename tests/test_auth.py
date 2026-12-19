from pulse.db import get_db
from pulse.rbac import SUPER_ADMIN
from pulse.users import UserRepository, seed_bootstrap_admin

from .conftest import ADMIN_PW, csrf_from, login


def test_bootstrap_admin_seeded_once(app):
    with app.app_context():
        db = get_db()
        assert db.users.count_documents({"role": SUPER_ADMIN}) == 1
        assert seed_bootstrap_admin(db, {"username": "other", "password": "x"}) is None
        admin = UserRepository(db).find_by_username("ADMIN")
        assert admin.must_change_password
        assert admin.doc["password_hash"] != ADMIN_PW


def test_anonymous_redirected_to_login(client):
    resp = client.get("/m/customer-tickets")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_bad_password_rejected(client):
    resp = login(client, "viewer1", "wrong")
    assert resp.status_code == 200
    assert "Incorrect username or password" in resp.get_data(as_text=True)


def test_disabled_user_cannot_sign_in(app, client):
    with app.app_context():
        get_db().users.update_one({"username": "viewer1"}, {"$set": {"active": False}})
    resp = login(client, "viewer1", "Viewer#2026x")
    assert "disabled" in resp.get_data(as_text=True)


def test_bootstrap_admin_must_change_password(client):
    resp = login(client, "admin", ADMIN_PW)
    assert resp.headers["Location"].endswith("/account/password")
    # Any other page sends them back to the password form.
    assert client.get("/m/dashboard").headers["Location"].endswith("/account/password")

    page = client.get("/account/password").get_data(as_text=True)
    resp = client.post("/account/password", data={
        "csrf_token": csrf_from(page), "current_password": ADMIN_PW,
        "new_password": "NewAdmin#2026", "confirm_password": "NewAdmin#2026"})
    assert resp.status_code == 302
    assert client.get("/admin/users").status_code == 200


def test_open_redirect_blocked(client):
    page = client.get("/login").get_data(as_text=True)
    resp = client.post("/login?next=https://evil.example/", data={
        "csrf_token": csrf_from(page), "username": "viewer1", "password": "Viewer#2026x"})
    assert resp.headers["Location"] == "/"


def test_login_requires_csrf(client):
    resp = client.post("/login", data={"username": "viewer1", "password": "Viewer#2026x"})
    assert resp.status_code == 400


def test_logout(client):
    login(client, "viewer1", "Viewer#2026x")
    page = client.get("/m/dashboard").get_data(as_text=True)
    client.post("/logout", data={"csrf_token": csrf_from(page)})
    assert client.get("/m/dashboard").status_code == 302
