"""Read-only database browser: role access set in User management, masking, filters."""
import pytest

from pulse import dbview
from pulse.db import get_db

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def test_super_admin_browses_and_secrets_are_hidden(seeded, client, app):
    change_admin_password(client)
    assert "Database browser" in client.get("/").get_data(as_text=True)
    html = client.get("/database/").get_data(as_text=True)
    assert "users" in html and "screens" in html
    users = client.get("/database/users").get_data(as_text=True)
    assert "admin" in users and "pbkdf2" not in users and "scrypt" not in users and "hidden" in users
    with app.app_context():
        uid = str(get_db().users.find_one({"username": "admin"})["_id"])
    doc = client.get("/database/users/" + uid).get_data(as_text=True)
    assert "admin" in doc and "password_hash" in doc and dbview.HIDDEN in doc
    assert client.get("/database/nope").status_code == 404
    assert client.get("/database/users/000000000000000000000000").status_code == 404


def test_filter_and_blocked_operators(seeded, client, app):
    change_admin_password(client)
    html = client.get('/database/users?q={"username": "admin"}').get_data(as_text=True)
    assert "1 of 1 documents" in html
    assert "must be JSON" in client.get("/database/users?q={bad").get_data(as_text=True)
    assert "not allowed" in client.get('/database/users?q={"$where": "1"}').get_data(as_text=True)
    with pytest.raises(dbview.QueryError):
        dbview.parse_filter('{"a": {"$elemMatch": {"$expr": 1}}}')
    assert dbview.parse_filter('{"_id": {"$oid": "000000000000000000000000"}}')["_id"]


def test_access_by_role_from_user_management(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    assert "Database browser" not in client.get("/").get_data(as_text=True)
    assert client.get("/database/").status_code == 403
    admin = app.test_client()
    change_admin_password(admin)
    assert "Database browser access" in admin.get("/admin/users").get_data(as_text=True)
    post(admin, "/admin/users/database-access", {"db_roles": ["editor", "super_admin", "x"]}, page="/admin/users")
    with app.app_context():
        assert dbview.allowed_roles(get_db()) == ["editor"]
    assert "Database browser" in client.get("/").get_data(as_text=True)
    assert client.get("/database/records").status_code == 200
    post(admin, "/admin/users/database-access", {}, page="/admin/users")
    assert client.get("/database/").status_code == 403
    # The browser never writes: GET only
    assert client.post("/database/records").status_code in (403, 405)
