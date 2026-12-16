import re

import pytest

from pulse import create_app
from pulse.db import get_db
from pulse.rbac import EDITOR, VIEWER
from pulse.users import UserRepository

ADMIN_PW = "Bootstrap#2026"


@pytest.fixture
def app(tmp_path):
    app = create_app(config_path=str(tmp_path / "missing.yaml"), overrides={
        "app": {"secret_key": "test-secret"},
        "mongo": {"uri": "mongomock://", "db_name": "pulse_test"},
        "storage": {"upload_path": str(tmp_path / "uploads")},
        "bootstrap_admin": {"username": "admin", "password": ADMIN_PW},
        "logging": {"level": "WARNING"},
    })
    app.config["TESTING"] = True
    with app.app_context():
        repo = UserRepository(get_db())
        repo.create("viewer1", "Viewer#2026x", VIEWER)
        repo.create("editor1", "Editor#2026x", EDITOR)
    yield app


@pytest.fixture
def client(app):
    return app.test_client()


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "no CSRF token in page"
    return match.group(1)


def login(client, username, password):
    page = client.get("/login")
    token = csrf_from(page.get_data(as_text=True))
    return client.post("/login", data={"username": username, "password": password,
                                       "csrf_token": token})
