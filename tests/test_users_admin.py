from pulse.db import get_db
from pulse.users import UserRepository

from .conftest import change_admin_password, login, post


def test_admin_adds_user_who_must_set_password(app, client):
    change_admin_password(client)
    resp = post(client, "/admin/users", {"username": "jdoe", "display_name": "Jane Doe",
                                         "role": "editor", "password": "Temp#12345"},
                page="/admin/users")
    assert resp.status_code == 302
    assert "Jane Doe" in client.get("/admin/users").get_data(as_text=True)
    new = app.test_client()
    resp = login(new, "jdoe", "Temp#12345")
    assert resp.headers["Location"].endswith("/account/password")


def test_add_user_validation(client):
    change_admin_password(client)
    html = post(client, "/admin/users", {"username": "viewer1", "role": "viewer",
                                         "password": "Temp#12345"},
                page="/admin/users").get_data(as_text=True)
    assert "already taken" in html
    html = post(client, "/admin/users", {"username": "x y", "role": "viewer",
                                         "password": "Temp#12345"},
                page="/admin/users").get_data(as_text=True)
    assert "Username must be" in html


def test_edit_role_disable_and_reset(app, client):
    change_admin_password(client)
    with app.app_context():
        uid = UserRepository(get_db()).find_by_username("viewer1").id
    other = app.test_client()
    login(other, "viewer1", "Viewer#2026x")
    url = "/admin/users/%s" % uid
    post(client, url, {"display_name": "V One", "role": "editor", "active": "1"}, page=url)
    assert other.get("/").status_code == 302  # role change signs the user out
    post(client, url, {"display_name": "V One", "role": "editor"}, page=url)  # untick enabled
    resp = login(app.test_client(), "viewer1", "Viewer#2026x")
    assert "disabled" in resp.get_data(as_text=True)
    post(client, url, {"display_name": "V One", "role": "editor", "active": "1"}, page=url)
    post(client, url, {"action": "reset_password", "password": "Reset#12345"}, page=url)
    resp = login(app.test_client(), "viewer1", "Reset#12345")
    assert resp.headers["Location"].endswith("/account/password")


def test_cannot_remove_last_super_admin(app, client):
    change_admin_password(client)
    with app.app_context():
        uid = UserRepository(get_db()).find_by_username("admin").id
    url = "/admin/users/%s" % uid
    html = post(client, url, {"display_name": "Admin", "role": "viewer", "active": "1"},
                page=url).get_data(as_text=True)
    assert "can&#39;t remove your own" in html or "can't remove your own" in html
    with app.app_context():
        assert UserRepository(get_db()).find_by_username("admin").role == "super_admin"


def test_cleanup_keeps_users(app, seeded):
    import os

    from pulse.cli import cleanup_test_data

    upload = app.config["UPLOAD_PATH"]
    os.makedirs(os.path.join(upload, "incident", "x"), exist_ok=True)
    open(os.path.join(upload, "incident", "x", "f.pdf"), "w").write("x")
    with app.app_context():
        db = get_db()
        users_before = db.users.count_documents({})
        counts = cleanup_test_data(db, upload)
        assert counts["screens"] == 1 and counts["menus"] == 3
        for name in ("menus", "screens", "records", "counters", "attachments"):
            assert db[name].count_documents({}) == 0
        assert db.users.count_documents({}) == users_before
    assert os.listdir(upload) == []


def test_cleanup_cli_requires_confirmation(app, seeded):
    runner = app.test_cli_runner()
    result = runner.invoke(args=["cleanup-data"], input="n\n")
    assert "Cancelled" in result.output
    with app.app_context():
        assert get_db().screens.count_documents({}) == 1
    result = runner.invoke(args=["cleanup-data", "--yes"])
    assert "Done." in result.output
    with app.app_context():
        assert get_db().screens.count_documents({}) == 0
