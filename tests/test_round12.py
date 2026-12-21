"""Round 12: one-line page title, slower login animation, dashboard access per user."""
from pulse.db import get_db
from pulse.users import UserRepository

from .conftest import change_admin_password, login, post
from .test_records import EDITOR


def test_title_is_one_line(seeded, client):
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    assert '<h1 class="title-line"><span class="t-parent">' in html and '<span class="t-sep"' in html
    assert '<div class="crumb">' not in html
    css = client.get("/static/css/theme.css").get_data(as_text=True)
    assert ".pulse-loader-mark { animation-duration: 4.8s, 4.8s; }" in css


def test_dashboard_access_per_user(seeded, client, app):
    with app.app_context():
        uid = UserRepository(get_db()).find_by_username(EDITOR[0]).id
    admin = app.test_client()
    change_admin_password(admin)
    assert "dash_sp" in admin.get("/admin/users/%s" % uid).get_data(as_text=True)
    # Only SP Onboarding stays ticked on the access matrix.
    post(admin, "/admin/access/dashboards", {"%s:dash_sp" % uid: "1"}, page="/admin/access/dashboards")
    with app.app_context():
        assert get_db().users.find_one({"username": EDITOR[0]})["dashboard_off"] == ["overview", "entities"]
    login(client, *EDITOR)
    resp = client.get("/")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/dashboard/sp-onboarding")
    assert client.get("/dashboard/entity-tickets").status_code == 403
    html = client.get("/dashboard/sp-onboarding").get_data(as_text=True)
    assert "SP Onboarding" in html and "Entity tickets" not in html
    # Nothing ticked: no Dashboard menu, landing goes to My records.
    url = "/admin/users/%s" % uid
    post(admin, url, {"action": "menu_access"}, page=url)
    resp = client.get("/")
    assert resp.headers["Location"].endswith("/my")
    assert "nav-dash" not in client.get("/my").get_data(as_text=True)
    # Super Admins always see every dashboard.
    assert admin.get("/").status_code == 200
