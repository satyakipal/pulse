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
    assert "New Incident" in html and "Save Incident" in html and "Tab 1 of 5" in html
    assert "INC-" in html and "_RCA.pdf" in html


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
    assert rec["number"].startswith("INC-") and rec["number"].endswith("-001")
    meta = rec["data"]["rca_document"]
    assert meta["stored_name"] == "%s_RCA.pdf" % rec["number"]
    assert os.path.isfile(os.path.join(app.config["UPLOAD_PATH"], meta["path"]))

    _create(client, title="DB failover slow", severity="p2")

    listing = client.get("/m/list-incident").get_data(as_text=True)
    assert "2 incidents" in listing and "Card auth failing" in listing
    assert "1 incident" in client.get("/m/list-incident?q=jira-42").get_data(as_text=True)
    assert "DB failover slow" in client.get("/m/list-incident?severity=p2").get_data(as_text=True)
    assert "Card auth" not in client.get("/m/list-incident?severity=p2").get_data(as_text=True)
    assert "1 incident" in client.get("/m/list-incident?q=P2").get_data(as_text=True)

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
