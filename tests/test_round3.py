"""Round 3: record numbers, comments, exports, PDF sections, pagination, screen locations."""
import io
import re

from openpyxl import load_workbook

from pulse import timefmt
from pulse.db import get_db
from pulse.menus import clean_acronym, default_acronym
from pulse.paging import parse_range

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def _record(app):
    with app.app_context():
        return get_db().records.find_one()


def test_acronyms():
    assert default_acronym("Incident Management") == "IM"
    assert default_acronym("Change") == "CHA"
    assert clean_acronym("ab", "x") == "AB"
    assert clean_acronym("", "Problem Record Tracker") == "PRT"


def test_numbers_run_per_acronym(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    _create(client, title="Second")
    with app.app_context():
        numbers = sorted(r["number"] for r in get_db().records.find())
    month = timefmt.now_local().strftime("%m-%y")
    assert numbers == ["%s-IM-001" % month, "%s-IM-002" % month]


def test_comment_on_create_and_later(seeded, client, app):
    login(client, *EDITOR)
    resp = _create(client, comment_text="Bridge opened",
                   comment_file=(io.BytesIO(b"log line"), "bridge.log"))
    assert resp.status_code == 302
    rec = _record(app)
    assert rec["comments"][0]["text"] == "Bridge opened"
    assert rec["comments"][0]["file"]["stored_name"].endswith(".log")
    url = "/s/incident/r/%s" % rec["_id"]
    resp = post(client, url + "/comment", {"comment_text": "Root cause found", "mode": "view"},
                page=url, content_type="multipart/form-data")
    assert resp.status_code == 302 and "#comments" in resp.headers["Location"]
    rec = _record(app)
    assert [c["text"] for c in rec["comments"]] == ["Bridge opened", "Root cause found"]
    html = client.get(url + "?mode=view").get_data(as_text=True)
    assert "Root cause found" in html and "Comments <span class=\"tab-count\">2</span>" in html
    cid = rec["comments"][0]["id"]
    assert client.get(url + "/comment/%s/file" % cid).data == b"log line"
    with app.app_context():
        assert get_db().audit.count_documents({"action": "commented"}) == 2
    # Empty comments are refused; viewers cannot comment.
    post(client, url + "/comment", {"comment_text": "  "}, page=url)
    assert len(_record(app)["comments"]) == 2
    post(client, "/logout", page="/")
    login(client, "viewer1", "Viewer#2026x")
    assert post(client, url + "/comment", {"comment_text": "hi"}, page=url).status_code == 403


def test_list_has_export_and_no_create_buttons(seeded, client):
    login(client, *EDITOR)
    _create(client)
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "Export to Excel" in html and 'id="export-modal"' in html and 'id="pdf-modal"' in html
    assert 'class="btn btn-primary" href="/m/create-incident"' not in html


def test_excel_export_with_time_frames(seeded, client, app):
    login(client, *EDITOR)
    _create(client, title="Card auth failing")
    _create(client, title="Payments slow")
    resp = client.get("/m/list-incident/export.xlsx?range=7d")
    assert resp.status_code == 200 and resp.mimetype.endswith("spreadsheetml.sheet")
    ws = load_workbook(io.BytesIO(resp.data)).active
    values = [[c.value for c in row] for row in ws.iter_rows()]
    header = next(r for r in values if r[0] == "Incident No")
    assert "Created (GST)" in header and "Created by" in header
    body = values[values.index(header) + 1:]
    assert len(body) == 2
    # Search applies, and a custom range in the past finds nothing.
    resp = client.get("/m/list-incident/export.xlsx?range=3m&q=Payments")
    ws = load_workbook(io.BytesIO(resp.data)).active
    assert sum(1 for r in ws.iter_rows(values_only=True) if r[0] and re.match(r"\d\d-\d\d-IM", str(r[0]))) == 1
    resp = client.get("/m/list-incident/export.xlsx?range=custom&from=2020-01-01&to=2020-01-31")
    ws = load_workbook(io.BytesIO(resp.data)).active
    assert not any(r[0] and re.match(r"\d\d-\d\d-IM", str(r[0])) for r in ws.iter_rows(values_only=True))
    # A custom range without dates goes back with a message.
    assert client.get("/m/list-incident/export.xlsx?range=custom").status_code == 302


def test_audit_export(seeded, client):
    login(client, *EDITOR)
    _create(client)
    html = client.get("/audit").get_data(as_text=True)
    assert "Export to Excel" in html
    resp = client.get("/audit/export.xlsx?range=today")
    ws = load_workbook(io.BytesIO(resp.data)).active
    rows = list(ws.iter_rows(values_only=True))
    assert any(r[3] == "Created" for r in rows if r and len(r) > 3)


def test_parse_range():
    since, until, label = parse_range({"range": "custom", "from": "2026-12-01", "to": "2026-12-01"})
    assert since.hour == 20 and (until - since).days == 1  # GST midnight is 20:00 UTC
    import pytest

    with pytest.raises(ValueError):
        parse_range({"range": "all"})  # no "all time" export any more: at most 1 year


def test_pdf_sections(seeded, client, app):
    login(client, *EDITOR)
    _create(client, comment_text="Bridge opened")
    rec = _record(app)
    url = "/s/incident/r/%s/report.pdf" % rec["_id"]
    full = client.get(url)
    assert full.status_code == 200 and full.data.startswith(b"%PDF")
    tab = seeded["tabs"][0]["id"]
    part = client.get(url + "?pick=1&tab=%s" % tab)
    assert part.status_code == 200 and len(part.data) < len(full.data)
    assert client.get(url + "?pick=1").status_code == 302  # nothing picked


def test_pagination_page_size(seeded, client):
    login(client, *EDITOR)
    for i in range(12):
        _create(client, title="Incident %d" % i)
    html = client.get("/m/list-incident?per_page=10").get_data(as_text=True)
    assert "1–10 of 12" in html and "Page 1 of 2" in html
    html = client.get("/m/list-incident?per_page=10&page=2").get_data(as_text=True)
    assert "11–12 of 12" in html


def test_screen_cards_show_menu_location(seeded, client):
    change_admin_password(client)
    html = client.get("/admin/screens").get_data(as_text=True)
    assert "Incident Management ›" in html and "loc-chip" in html
    html = client.get("/admin/users").get_data(as_text=True)
    assert "of 4 users" in html or "of 3 users" in html
