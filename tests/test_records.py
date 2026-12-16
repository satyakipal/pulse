import io
import os

from pulse.db import get_db

from .conftest import login, post

EDITOR = ("editor1", "Editor#2026x")


def _create(client, **data):
    base = {"severity": "p1", "status": "open", "title": "Card auth failing",
            "detected_at": "2026-12-16T09:30", "ref_type": "jira"}
    base.update(data)
    return post(client, "/m/create-incident", base, page="/m/create-incident",
                content_type="multipart/form-data")


def test_create_form_renders_tabs(seeded, client):
    login(client, *EDITOR)
    html = client.get("/m/create-incident").get_data(as_text=True)
    for tab in ("1. General Information", "2. Categorization &amp; Impact", "5. Documents &amp; Reports"):
        assert tab in html
    assert "New Incident" in html and "Save Incident" in html and "Tab 1 of 6" in html and "6. Comments" in html
    assert "-IM-0001" in html and "_RCA.pdf" in html


def test_required_fields_enforced(seeded, client):
    login(client, *EDITOR)
    resp = _create(client, title="", detected_at="")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "This field is required." in html
    with client.application.app_context():
        assert get_db().records.count_documents({}) == 0


def test_create_with_upload_list_search_and_download(seeded, client, app):
    login(client, *EDITOR)
    resp = _create(client, ref_no="JIRA-42",
                   rca_document=(io.BytesIO(b"%PDF-1.4 test"), "rca.pdf"))
    assert resp.status_code == 302, resp.get_data(as_text=True)
    with app.app_context():
        rec = get_db().records.find_one()
    import re
    assert re.match(r"^\d{2}-\d{2}-IM-0001$", rec["number"])
    meta = rec["data"]["rca_document"]
    assert meta["stored_name"] == "%s_RCA.pdf" % rec["number"]
    assert os.path.isfile(os.path.join(app.config["UPLOAD_PATH"], meta["path"]))

    _create(client, title="DB failover slow", severity="p2")

    listing = client.get("/m/list-incident").get_data(as_text=True)
    assert "Showing 2 Incidents" in listing and "Card auth failing" in listing
    assert "Showing 1 Incident<" in client.get("/m/list-incident?q=jira-42").get_data(as_text=True)
    assert "DB failover slow" in client.get("/m/list-incident?severity=p2").get_data(as_text=True)
    assert "Card auth" not in client.get("/m/list-incident?severity=p2").get_data(as_text=True)
    assert "Showing 1 Incident<" in client.get("/m/list-incident?q=P2").get_data(as_text=True)

    url = "/s/incident/r/%s" % rec["_id"]
    page = client.get(url).get_data(as_text=True)
    assert "Download Current File" in page
    dl = client.get(url + "/file/rca_document")
    assert dl.status_code == 200 and dl.data == b"%PDF-1.4 test"


def test_edit_keeps_number_and_records_history(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        rec = get_db().records.find_one()
    url = "/s/incident/r/%s" % rec["_id"]
    resp = post(client, url, {"severity": "p1", "status": "resolved", "title": "Card auth failing", "ref_type": "jira",
                              "detected_at": "2026-12-16T09:30"}, page=url,
                content_type="multipart/form-data")
    assert resp.status_code == 302
    with app.app_context():
        after = get_db().records.find_one()
    assert after["number"] == rec["number"] and after["data"]["status"] == "resolved"
    assert after["history"][-1]["fields"] == ["status"]


def test_viewer_is_read_only(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    client.get("/logout")
    with app.app_context():
        rec = get_db().records.find_one()
    viewer = app.test_client()
    login(viewer, "viewer1", "Viewer#2026x")
    url = "/s/incident/r/%s" % rec["_id"]
    html = viewer.get(url).get_data(as_text=True)
    assert "Save Incident" not in html and "disabled" in html
    assert post(viewer, url, {"title": "x"}, page=url).status_code == 403


def test_bad_file_type_rejected(seeded, client):
    login(client, *EDITOR)
    resp = _create(client, rca_document=(io.BytesIO(b"x"), "evil.exe"))
    assert "Allowed file types" in resp.get_data(as_text=True)


def test_retired_option_kept_on_old_records(seeded, client, app):
    from pulse.screens import ScreenRepository

    login(client, *EDITOR)
    _create(client, status="in_progress")
    with app.app_context():
        repo = ScreenRepository(get_db())
        s = repo.by_slug("incident")
        f = next(x for x in s["fields"] if x["key"] == "status")
        opts = [dict(o, active=o["value"] != "in_progress") for o in f["options"]]
        repo.save_field(s, dict(f, options=opts, required="1" if f["required"] else ""), f["id"])
        rec = get_db().records.find_one()
    url = "/s/incident/r/%s" % rec["_id"]
    html = client.get(url).get_data(as_text=True)
    assert "In Progress (retired)" in html
    # Saving again with the retired value is allowed; a new record can't pick it.
    ok = post(client, url, {"severity": "p1", "status": "in_progress", "title": "t",
                            "detected_at": "2026-12-16T09:30"}, page=url,
              content_type="multipart/form-data")
    assert ok.status_code == 302
    bad = _create(client, status="in_progress")
    assert "Choose one of the listed options" in bad.get_data(as_text=True)


def test_list_actions_view_delete_and_zip(seeded, client, app):
    login(client, *EDITOR)
    _create(client, rca_document=(io.BytesIO(b"rca"), "rca.pdf"),
            incident_report=(io.BytesIO(b"rep"), "rep.pdf"))
    _create(client, title="No files here")
    with app.app_context():
        with_files = get_db().records.find_one({"data.title": "Card auth failing"})
        plain = get_db().records.find_one({"data.title": "No files here"})
    html = client.get("/m/list-incident").get_data(as_text=True)
    base = "/s/incident/r/%s" % with_files["_id"]
    for href in (base + "?mode=view", base + "/report.pdf", base + "/delete"):
        assert href in html
    # Read-only view for an editor who clicks the eye icon.
    view = client.get(base + "?mode=view").get_data(as_text=True)
    assert "Save Incident" not in view
    assert "Save Incident" in client.get(base).get_data(as_text=True)

    import zipfile
    z = zipfile.ZipFile(io.BytesIO(client.get(base + "/files.zip").data))
    assert sorted(z.namelist()) == sorted(["%s_RCA.pdf" % with_files["number"],
                                           "%s_Report.pdf" % with_files["number"]])
    assert client.get("/s/incident/r/%s/files.zip" % plain["_id"]).status_code == 404

    resp = post(client, base + "/delete", page="/m/list-incident")
    assert resp.status_code == 302
    listing = client.get("/m/list-incident").get_data(as_text=True)
    assert "Showing 1 Incident<" in listing and "Card auth failing" not in listing
    assert client.get(base).status_code == 404
    with app.app_context():
        assert get_db().records.find_one({"_id": with_files["_id"]})["deleted"] is True


def test_viewer_cannot_delete(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        rec = get_db().records.find_one()
    viewer = app.test_client()
    login(viewer, "viewer1", "Viewer#2026x")
    url = "/s/incident/r/%s" % rec["_id"]
    assert url + "/delete" not in viewer.get("/m/list-incident").get_data(as_text=True)
    assert post(viewer, url + "/delete", page="/m/list-incident").status_code == 403


def test_period_filter(seeded, client, app):
    from datetime import datetime, timedelta, timezone

    login(client, *EDITOR)
    _create(client, title="Recent one")
    _create(client, title="Old one")
    with app.app_context():
        get_db().records.update_one({"data.title": "Old one"}, {"$set": {
            "created_at": datetime.now(timezone.utc) - timedelta(days=60)}})
    month = client.get("/m/list-incident?period=1m").get_data(as_text=True)
    assert "Recent one" in month and "Old one" not in month
    assert "Old one" in client.get("/m/list-incident?period=all").get_data(as_text=True)


def test_chip_colour_from_option(seeded, client):
    login(client, *EDITOR)
    _create(client)
    html = client.get("/m/list-incident").get_data(as_text=True)
    assert "chip-c-red" in html and "chip-c-indigo" in html


def test_pdf_report_grouped_by_tab(seeded, client, app):
    login(client, *EDITOR)
    _create(client, ref_no="JIRA-42", root_cause="**DNS** outage\n- step one",
            rca_document=(io.BytesIO(b"%PDF-1.4 x"), "rca.pdf"))
    with app.app_context():
        rec = get_db().records.find_one()
    base = "/s/incident/r/%s" % rec["_id"]
    assert base + "/report.pdf" in client.get("/m/list-incident").get_data(as_text=True)
    resp = client.get(base + "/report.pdf")
    assert resp.status_code == 200 and resp.mimetype == "application/pdf"
    assert resp.data.startswith(b"%PDF")
    assert "%s_Report.pdf" % rec["number"] in resp.headers["Content-Disposition"]

    from pulse.reports import build_record_pdf
    from pulse.screens import ScreenRepository
    with app.app_context():
        s = ScreenRepository(get_db()).by_slug("incident")
        assert build_record_pdf(s, rec, "Pulse", "Tester").startswith(b"%PDF")


def test_viewer_can_download_pdf(seeded, client, app):
    login(client, *EDITOR)
    _create(client)
    with app.app_context():
        rec = get_db().records.find_one()
    viewer = app.test_client()
    login(viewer, "viewer1", "Viewer#2026x")
    assert viewer.get("/s/incident/r/%s/report.pdf" % rec["_id"]).status_code == 200
