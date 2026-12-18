"""Email ticket: user email addresses, per-screen email template, mail pop-up and sending."""
import smtplib

from pulse.db import get_db
from pulse.screens import ScreenRepository
from pulse.users import UserRepository

from .conftest import login, post
from .test_records import EDITOR, _create


class FakeSMTP:
    sent = []

    def __init__(self, host, port, timeout=None, **kw):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self):
        pass

    def has_extn(self, name):
        return False

    def starttls(self, context=None):
        raise AssertionError("no STARTTLS when the server does not offer it")

    def login(self, u, p):
        raise AssertionError("no login without a username")

    def send_message(self, msg, to_addrs=None):
        FakeSMTP.sent.append((msg, to_addrs))


def _mail_on(app, monkeypatch):
    app.config["PULSE"]["mail"].update(host="smtp.test", from_address="pulse@test.local", base_url="http://pulse.test")
    FakeSMTP.sent = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)


def _emails(app):
    with app.app_context():
        db = get_db()
        db.users.update_one({"username": "editor1"}, {"$set": {"email": "editor1@test.local"}})
        db.users.update_one({"username": "viewer1"}, {"$set": {"email": "viewer1@test.local"}})


def test_user_email_is_validated_and_saved(app):
    from pulse.users import UserError

    with app.app_context():
        repo = UserRepository(get_db())
        u = repo.admin_create("mailer", "Mail Person", "editor", "Mailer#2026x", "admin", email="mp@test.local")
        assert repo.get(u.id).email == "mp@test.local"
        try:
            repo.admin_create("bad", "Bad", "editor", "Mailer#2026x", "admin", email="not-an-email")
            assert False
        except UserError:
            pass


def test_email_template_page_and_send(seeded, client, app, monkeypatch):
    _mail_on(app, monkeypatch)
    _emails(app)
    with app.app_context():
        sr = ScreenRepository(get_db())
        sr.set_email_template(sr.by_slug("incident"), ["title", "status", "ref_no", "impact_summary"], "{number} | {title}")
    login(client, *EDITOR)
    _create(client, title="Card auth failing", ref_no="JIRA-7", impact_summary="Line one\nLine two")
    with app.app_context():
        rec = get_db().records.find_one()
    html = client.get("/m/list-incident").get_data(as_text=True)
    url = "/s/incident/r/%s/email" % rec["_id"]
    assert 'data-modal-open="mail-modal"' in html and url in html and "viewer1@test.local" in html
    assert 'data-href' not in html  # rows do not open on click
    resp = post(client, url, {"to": ["viewer1"], "cc_me": "1", "note": "FYI", "next": "/m/list-incident"},
                page="/m/list-incident")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/m/list-incident")
    msg, to = FakeSMTP.sent[0]
    assert to == ["viewer1@test.local", "editor1@test.local"]
    assert msg["Subject"] == "%s | Card auth failing" % rec["number"]
    body = msg.get_body(("html",)).get_content()
    assert "Card auth failing" in body and "JIRA-7" in body and "Maintained by DV Operation Team" in body
    assert "Severity" not in body  # not ticked for email
    assert "http://pulse.test/s/incident/r/%s" % rec["_id"] in body and "cid:pulse-logo" in body
    assert "Line one<br>Line two" in body and "FYI" in body
    assert "updated" not in body.lower()
    with app.app_context():
        entry = get_db().audit.find_one({"action": "emailed"})
        assert entry and "Viewer" in entry["changes"][0]["new"] or "viewer1" in entry["changes"][0]["new"]
        assert get_db().notifications.count_documents({"audit_id": entry["_id"]}) == 0


def test_email_needs_recipients_and_setup(seeded, client, app):
    _emails(app)
    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        rec = get_db().records.find_one()
    url = "/s/incident/r/%s/email" % rec["_id"]
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "Email is not set up" in html
    post(client, url, {"to": ["viewer1"]}, page="/m/list-incident")
    assert "Email is not set up" in client.get("/m/list-incident").get_data(as_text=True)
    post(client, url, {}, page="/m/list-incident")
    assert "Choose at least one person" in client.get("/m/list-incident").get_data(as_text=True)


def test_admin_email_template(seeded, client, app):
    from .conftest import change_admin_password

    change_admin_password(client)
    with app.app_context():
        sid = ScreenRepository(get_db()).by_slug("incident")["_id"]
    page = "/admin/screens/%s/email" % sid
    assert "Fields to include" in client.get(page).get_data(as_text=True)
    post(client, page, {"in_email": ["title", "severity"], "subject": "{number} - {track}"}, page=page)
    with app.app_context():
        s = ScreenRepository(get_db()).by_slug("incident")
    assert [f["key"] for f in ScreenRepository.email_fields(s)] == ["severity", "title"]
    assert s["email"]["subject"] == "{number} - {track}"
    assert "Maintained by DV Operation Team" in client.get(page + "/preview").get_data(as_text=True)


def test_subject_builder_renders_text_and_field_values(seeded, app):
    from pulse.mailer import render_subject, subject_for

    assert render_subject("INC  - {severity} | {title}{missing}", {"severity": "P1", "title": "DB down"}) == "INC - P1 | DB down"
    with app.app_context():
        s = ScreenRepository(get_db()).by_slug("incident")
        s.setdefault("email", {})["subject"] = "Alert: {severity} / {number}"
        rec = {"number": "12-26-INC-001", "data": {"severity": "P1"}}
        assert subject_for(s, rec, "DB down", "Incidents") == "Alert: P1 / 12-26-INC-001"
        s["email"]["subject"] = "{nothing}"
        assert subject_for(s, rec, "DB down", "Incidents") == "12-26-INC-001 · DB down"


def test_email_template_page_has_subject_builder(seeded, client, app):
    from .conftest import change_admin_password

    change_admin_password(client)
    with app.app_context():
        sid = ScreenRepository(get_db()).by_slug("incident")["_id"]
    html = client.get("/admin/screens/%s/email" % sid).get_data(as_text=True)
    assert "data-subject-builder" in html and "+ Insert field value" in html and "Severity" in html
