"""Bulk ticket upload: permission, sidebar, file reading, mapping, lookup values, validation
(per-row problems and duplicates), import of passing rows, templates, history, audit."""
import io
import re
from datetime import datetime

from openpyxl import Workbook

from pulse import bulk
from pulse.db import get_db
from pulse.records import RecordRepository
from pulse.screens import ScreenRepository
from pulse.users import UserRepository

from .conftest import login, post
from .test_records import EDITOR, _create

HEAD = ["Ticket Ref", "Source", "Prio", "State", "Issue", "Logged On", "Agent", "Notes"]


def _xlsx(rows, head=HEAD, sheet="Tickets"):
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(head)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def _allow(app, username="editor1", on=True):
    with app.app_context():
        get_db().users.update_one({"username": username}, {"$set": {"bulk_upload": on}})


def _menu_id(app):
    with app.app_context():
        return str(get_db().menus.find_one({"slug": "create-incident"})["_id"])


def _start(client, app, rows, **kw):
    data = {"menu": _menu_id(app), "file": (_xlsx(rows, **kw), "tickets.xlsx")}
    resp = post(client, "/tools/bulk/new", data, page="/tools/bulk/new",
                content_type="multipart/form-data")
    assert resp.status_code == 302, resp.get_data(as_text=True)[:2000]
    return resp.headers["Location"].rstrip("/").split("/")[-1]


def _map(client, upload_id, extra=None, action="next"):
    # Ticket Ref -> ref_no + primary, Source -> ref_type, Prio -> severity, State -> status,
    # Issue -> title, Logged On -> detected_at (+ ticket month), Agent -> owner
    data = {"map_0": "ref_no", "map_1": "ref_type", "map_2": "severity", "map_3": "status",
            "map_4": "title", "map_5": "detected_at", "map_6": "_owner", "primary": "0",
            "date_column": "5", "date_format": "dmy", "action": action}
    data.update(extra or {})
    page = "/tools/bulk/%s/map" % upload_id
    return post(client, page, data, page=page)


ROWS = [
    ["SD-1", "Jira", "High", "WIP", "Card auth failing", "14/11/2026 09:12", "editor1", "x"],
    ["SD-2", "Email", "Low", "Open", "OTP not received", "15/12/2026 10:40", "", ""],
    ["SD-3", "Jira", "High", "Closed", "", "15/12/2026 08:02", "", ""],           # no title
    ["SD-4", "Jira", "High", "Open", "Bad date", "31/13/2026", "", ""],            # bad date
    ["SD-5", "Jira", "High", "Re-opened", "Odd status", "01/12/2026", "", ""],     # unmapped status
    ["SD-1", "Jira", "High", "Open", "Repeat of row 2", "01/12/2026", "", ""],     # twice in file
    ["SD-6", "Jira", "High", "Open", "Unknown agent", "02/12/2026", "j.doe", ""],  # bad user
    [None, "Jira", "High", "Open", "No ref", "02/12/2026", "", ""],                 # no primary
]


def test_permission_and_sidebar(seeded, client, app):
    login(client, *EDITOR)
    assert client.get("/tools/bulk/new").status_code == 403
    assert "Bulk upload" not in client.get("/my").get_data(as_text=True)
    _allow(app)
    html = client.get("/my").get_data(as_text=True)
    for text in ("Tools", "Bulk upload", "Initiate upload", "Upload templates", "Upload history"):
        assert text in html
    assert 'data-remember="nav-menus"' in html and 'data-remember="nav-tools"' in html
    html = client.get("/tools/bulk/new").get_data(as_text=True)
    assert "Incident Management" in html and "2,500 rows" in html
    # viewers never, even with the flag
    other = app.test_client()
    login(other, "viewer1", "Viewer#2026x")
    _allow(app, "viewer1")
    assert other.get("/tools/bulk/new").status_code == 403


def test_admin_sets_bulk_permission(client, app):
    from .conftest import change_admin_password

    change_admin_password(client)
    with app.app_context():
        uid = str(get_db().users.find_one({"username": "editor1"})["_id"])
    page = "/admin/users/%s" % uid
    assert "Bulk upload allowed" in client.get(page).get_data(as_text=True)
    post(client, page, {"display_name": "Ed", "role": "editor", "active": "1", "bulk_upload": "1"}, page=page)
    with app.app_context():
        assert get_db().users.find_one({"username": "editor1"})["bulk_upload"] is True


def test_read_workbook_limits(tmp_path):
    path = tmp_path / "big.xlsx"
    path.write_bytes(_xlsx([["a"] for _ in range(bulk.MAX_ROWS + 1)], head=["Ref"]).getvalue())
    try:
        bulk.read_workbook(str(path))
        assert False, "should refuse"
    except bulk.BulkError as exc:
        assert "2,500" in str(exc)
    path.write_bytes(_xlsx([["a", None], [None, None], ["b", 3.0]], head=["Ref", "N"]).getvalue())
    parsed = bulk.read_workbook(str(path))
    assert parsed["headers"] == ["Ref", "N"] and [r["v"] for r in parsed["rows"]] == [["a", None], ["b", 3]]
    assert [r["n"] for r in parsed["rows"]] == [2, 4]


def test_parse_dates():
    assert bulk.parse_date("14/11/2026 09:12") == datetime(2026, 11, 14, 9, 12)
    assert bulk.parse_date("11/14/2026", "mdy") == datetime(2026, 11, 14)
    assert bulk.parse_date("2026-11-14 09:12:00") == datetime(2026, 11, 14, 9, 12)
    assert bulk.parse_date("14-Nov-2026 9:12 pm") == datetime(2026, 11, 14, 21, 12)
    assert bulk.parse_date("31/13/2026") is None
    assert bulk.parse_date(46340) == datetime(2026, 11, 14)


def test_full_upload_flow(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    _create(client, ref_no="SD-2", title="Already here")  # makes row SD-2 a duplicate
    uid = _start(client, app, ROWS)
    html = client.get("/tools/bulk/" + uid).get_data(as_text=True)
    assert "tickets.xlsx" in html and "SD-1" in html and "8 rows" in html
    html = client.get("/tools/bulk/%s/map" % uid).get_data(as_text=True)
    assert "Map Excel columns" in html and "Owner (built-in)" in html
    resp = _map(client, uid)
    assert resp.headers["Location"].endswith("/values")
    html = client.get("/tools/bulk/%s/values" % uid).get_data(as_text=True)
    assert "Excel “State” → Status" in html and "needs a value" in html
    # map the file's values: WIP -> In Progress, High/Low -> P1/P2 (Re-opened left unmatched)
    page = "/tools/bulk/%s/values" % uid
    fields = re.findall(r'name="lkf__(\d+)" value="([^"]+)"><input type="hidden" name="lkr__\d+" value="([^"]*)"', html)
    wanted = {("status", "wip"): "in_progress", ("severity", "high"): "p1", ("severity", "low"): "p2"}
    data = {"action": "next"}
    for n, key, low in fields:
        data["lkf__" + n], data["lkr__" + n] = key, low
        data["lkv__" + n] = wanted.get((key, low), "")
    resp = post(client, page, data, page=page)
    assert resp.headers["Location"].endswith("/validate")
    html = client.get("/tools/bulk/%s/validate" % uid).get_data(as_text=True)
    assert "Not validated yet" in html and "disabled>Import tickets" in html
    post(client, "/tools/bulk/%s/validate" % uid, {"action": "validate"}, page=page)
    html = client.get("/tools/bulk/%s/validate" % uid).get_data(as_text=True)
    assert "Import 1/8 tickets" in html
    for text in ("Issue → Title", "Title is mandatory", "31/13/2026", "No Status option is mapped to “Re-opened”",
                 "No active user “j.doe”", "Primary field is empty", "already in Pulse", "twice in file"):
        assert text in html, text
    # import: only the passing row becomes a ticket, with the month of its own date
    resp = post(client, "/tools/bulk/%s/import" % uid, {}, page=page)
    assert resp.status_code == 302
    html = client.get("/tools/bulk/" + uid).get_data(as_text=True)
    assert "Upload BU-" in html and "Download result file" in html
    with app.app_context():
        db = get_db()
        made = list(db.records.find({"bulk_id": {"$exists": True}}))
        assert len(made) == 1
        r = made[0]
        assert r["number"].startswith("11-26-IM-") and r["data"]["ref_no"] == "SD-1"
        assert r["data"]["status"] == "in_progress" and r["data"]["severity"] == "p1"
        assert r["owner"] == "editor1" and r["history"][0]["via"] == "bulk upload"
        assert r["created_at"].month == 11
        # one audit entry and one notification per user for the whole upload
        entries = list(db.audit.find({"action": "uploaded"}))
        assert len(entries) == 1 and entries[0]["number"].startswith("BU-")
        assert db.audit.count_documents({"record_id": r["_id"]}) == 0
        admin = db.users.find_one({"username": "admin"})
        assert db.notifications.count_documents({"audit_id": entries[0]["_id"], "user_id": admin["_id"]}) == 1
    # result file, history, notification link
    rep = client.get("/tools/bulk/%s/report" % uid)
    assert rep.status_code == 200 and rep.mimetype.endswith("sheet")
    assert "tickets.xlsx" in client.get("/tools/bulk/history").get_data(as_text=True)
    with app.app_context():
        loc = client.get("/notifications/open/" + uid).headers["Location"]
    assert loc.endswith("/tools/bulk/" + uid)
    # a second import of the same upload does nothing
    post(client, "/tools/bulk/%s/import" % uid, {}, page="/my")
    with app.app_context():
        assert get_db().records.count_documents({"bulk_id": {"$exists": True}}) == 1


def test_changing_mapping_needs_new_validation(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:2])
    _map(client, uid)
    post(client, "/tools/bulk/%s/validate" % uid, {"action": "validate"}, page="/my")
    assert "Import" in client.get("/tools/bulk/%s/validate" % uid).get_data(as_text=True)
    _map(client, uid, {"date_format": "mdy"}, action="save")
    html = client.get("/tools/bulk/%s/validate" % uid).get_data(as_text=True)
    assert "changed since the last check" in html
    resp = post(client, "/tools/bulk/%s/import" % uid, {}, page="/my")
    assert resp.headers["Location"].endswith("/validate")


def test_mapping_problems_block_next(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:1])
    resp = _map(client, uid, {"map_4": "", "primary": "", "date_column": ""})
    assert resp.headers["Location"].endswith("/map")
    html = client.get("/tools/bulk/%s/map" % uid).get_data(as_text=True)
    assert "Title is mandatory" in html and "primary field" in html and "date column" in html
    # a fixed value satisfies a mandatory field that isn't in the file
    resp = _map(client, uid, {"map_4": "", "fixed_title": "Imported ticket"})
    assert resp.headers["Location"].endswith("/values")


def test_templates_shared_and_reused(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:2])
    _map(client, uid, {"template_name": "Daily dump"}, action="save_template")
    with app.app_context():
        tpl = get_db().bulk_templates.find_one({"name": "Daily dump"})
        assert tpl and tpl["mapping"]["primary"] == "ref_no" and tpl["mapping"]["date_column"] == "Logged On"
    html = client.get("/tools/bulk/templates").get_data(as_text=True)
    assert "Daily dump" in html and "Reference Number (Ref No)" in html
    # another editor allowed to upload sees and uses it; the mapping comes with it
    with app.app_context():
        UserRepository(get_db()).create("editor2", "Editor#2026y", "editor")
    _allow(app, "editor2")
    client = app.test_client()
    login(client, "editor2", "Editor#2026y")
    assert "Daily dump" in client.get("/tools/bulk/templates").get_data(as_text=True)
    data = {"template": str(tpl["_id"]), "file": (_xlsx(ROWS[:1]), "next.xlsx")}
    resp = post(client, "/tools/bulk/new", data, page="/tools/bulk/new", content_type="multipart/form-data")
    nid = resp.headers["Location"].split("/")[-1]
    with app.app_context():
        up = get_db().bulk_uploads.find_one({"username": "editor2"})
        assert str(up["_id"]) == nid and up["mapping"]["primary"] == "ref_no"
    # editor2 can't overwrite or delete editor1's template
    post(client, "/tools/bulk/%s/map" % nid, {"template_name": "daily dump", "action": "save_template",
                                              "map_0": "ref_no", "primary": "0", "date_column": "5"},
         page="/tools/bulk/%s/map" % nid)
    assert client.post("/tools/bulk/templates/%s/delete" % tpl["_id"]).status_code in (400, 403)
    # editor1's draft isn't visible to editor2
    assert client.get("/tools/bulk/%s/map" % uid).status_code == 403


def test_unique_fields_checked(seeded, client, app):
    with app.app_context():
        sr = ScreenRepository(get_db())
        s = sr.by_slug("incident")
        for key in ("ref_no", "ref_type"):
            f = next(x for x in s["fields"] if x["key"] == key)
            sr.save_field(s, dict(f, unique="1"), field_id=f["id"])
            s = sr.by_slug("incident")
        RecordRepository.ensure_indexes(get_db())
    _allow(app)
    login(client, *EDITOR)
    _create(client, ref_no="SD-9", ref_type="jira", title="Existing")
    rows = [["SD-9", "Email", "P1", "Open", "Different type", "01/12/2026", "", ""]]
    uid = _start(client, app, rows)
    _map(client, uid, {"primary": "4", "map_4": "title"})  # primary = Title, so not a duplicate
    with app.app_context():
        screen = ScreenRepository(get_db()).by_slug("incident")
        up = get_db().bulk_uploads.find_one()
        repo = bulk.BulkRepository(get_db(), app.config["UPLOAD_PATH"])
        res = bulk.validate(get_db(), screen, repo.rows(up), up["mapping"])
        assert len(res["ok"]) == 1, (res["fails"], res["dups"])  # SD-9 + Email is a new combination
        rows2 = repo.rows(up)
        rows2["rows"][0]["v"][1] = "Jira"
        res = bulk.validate(get_db(), screen, rows2, up["mapping"])
        assert res["fails"] and res["fails"][0]["problems"][0]["check"] == "unique"
