"""Beta mode: Super Admin marks a test server; badge by the logo, coloured side bar, tab prefix."""
from pulse import backup as bk
from pulse import environment
from pulse.db import get_db

from .conftest import change_admin_password, login, post


def test_off_by_default(seeded, client):
    change_admin_password(client)
    html = client.get("/").get_data(as_text=True)
    assert 'data-env="beta"' not in html and 'class="env-badge"' not in html
    assert "Beta mode" in client.get("/admin/system").get_data(as_text=True)


def test_turn_on_shows_badge_colour_and_title(seeded, client, app):
    change_admin_password(client)
    r = post(client, "/admin/system/beta", {"beta": "1", "label": "  uat  ", "colour": "teal"},
             page="/admin/system/beta", follow_redirects=True)
    assert "Beta mode is on" in r.get_data(as_text=True)
    with app.app_context():
        cfg = environment.get(get_db())
    assert cfg["beta"] and cfg["label"] == "uat" and cfg["colour"] == "teal" and cfg["by"] == "admin"
    html = client.get("/").get_data(as_text=True)
    assert 'data-env="beta" data-env-colour="teal"' in html
    assert '<span class="env-badge"' in html and ">uat</span>" in html
    assert "<title>[uat] " in html
    # sign-in page shows it too
    page = app.test_client().get("/login").get_data(as_text=True)
    assert "env-badge-lg" in page and "not production" in page


def test_turn_off_and_bad_values(seeded, client, app):
    change_admin_password(client)
    post(client, "/admin/system/beta", {"beta": "1", "label": "x" * 40, "colour": "purple"}, page="/admin/system/beta")
    with app.app_context():
        cfg = environment.get(get_db())
    assert len(cfg["label"]) == environment.MAX_LABEL and cfg["colour"] == environment.DEFAULT_COLOUR
    post(client, "/admin/system/beta", {"label": "BETA", "colour": "rose"}, page="/admin/system/beta")
    assert 'data-env="beta"' not in client.get("/").get_data(as_text=True)


def test_only_super_admin(seeded, client):
    login(client, "editor1", "Editor#2026x")
    assert client.get("/admin/system/beta").status_code in (302, 403)


def test_backups_never_carry_beta_mode():
    assert environment.SETTING_ID in bk.RUNTIME_SETTINGS
