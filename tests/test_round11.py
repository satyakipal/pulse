"""Round 11: user deletion guard, editor-only user fields, column chooser for Super Admin,
type-to-filter drop-downs, remove-all options, 12-hour times."""
from datetime import datetime

from pulse.db import get_db
from pulse.records import display_value, user_choices
from pulse.users import UserError, UserRepository

from .conftest import change_admin_password, login, post
from .test_records import EDITOR


def test_delete_user_keeps_one_super_admin(app, client):
    change_admin_password(client)
    with app.app_context():
        repo = UserRepository(get_db())
        admin = repo.find_by_username("admin")
        second = repo.admin_create("boss2", "Boss Two", "super_admin", "Temp#12345", created_by="admin")
        viewer = repo.find_by_username("viewer1")
    # A normal user can be deleted.
    url = "/admin/users/%s" % viewer.id
    assert "Delete viewer1" in client.get(url).get_data(as_text=True)
    post(client, url, {"action": "delete"}, page=url)
    with app.app_context():
        assert UserRepository(get_db()).find_by_username("viewer1") is None
    # You can't delete yourself (no button, and the server refuses).
    url = "/admin/users/%s" % admin.id
    assert "Delete admin" not in client.get(url).get_data(as_text=True)
    html = post(client, url, {"action": "delete"}, page=url).get_data(as_text=True)
    assert "delete your own account" in html
    # The other Super Admin can go while one is left; the last one can't.
    with app.app_context():
        repo = UserRepository(get_db())
        repo.admin_delete(second, admin)
        assert repo.find_by_username("boss2") is None
        try:
            repo.admin_delete(admin, second)
            raise AssertionError("last Super Admin was deleted")
        except UserError as exc:
            assert "At least one active Super Admin" in str(exc)


def test_user_fields_list_editors_only(app):
    with app.test_request_context():
        repo = UserRepository(get_db())
        repo.admin_create("ed2", "Ed Two", "editor", "Temp#12345", created_by="admin")
        names = [u for u, _ in user_choices()]
        assert "editor1" in names and "ed2" in names
        assert "admin" not in names and "viewer1" not in names
        everyone = [u for u, _ in user_choices(editors_only=False)]
        assert "admin" in everyone and "viewer1" in everyone


def test_dropdowns_type_to_filter_and_remove_all(seeded, client, app):
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    assert "data-combo" in html
    js = client.get("/static/js/app.js").get_data(as_text=True)
    assert "pulsePlace" in js and "select[data-combo]" in js and "time_24hr: false" in js
    assert "d M Y h:i K" in js and ".sidebar details.nav-group" in js
    admin = app.test_client()
    change_admin_password(admin)
    sid = str(seeded["_id"])
    field = next(f for f in seeded["fields"] if f["key"] == "severity")
    page = admin.get("/admin/screens/%s/fields/%s" % (sid, field["id"]))
    assert "data-opt-clear" in page.get_data(as_text=True)


def test_datetime_shows_am_pm():
    field = {"data_type": "datetime", "control": "datetime"}
    assert display_value(field, datetime(2026, 12, 17, 15, 5)) == "17 Dec 2026 03:05 PM"
