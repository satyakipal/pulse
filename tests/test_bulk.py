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


# ---------------------------------------------------------------- round 2 feedback
def _wide_file(tmp_path):
    """Header and data in A..D with an empty column B-gap, formatting out to XFD (16,384)."""
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.append(["Ticket Ref", None, "Issue", "Logged On"])
    ws.append(["SD-1", None, "Card auth failing", "14/11/2026"])
    ws.append([None, None, None, None])          # empty row in the middle
    ws.append(["SD-2", "   ", "OTP not received", "15/11/2026"])
    ws.cell(row=1, column=16384).font = Font(bold=True)   # styled far-right cell
    ws.cell(row=2, column=200).value = "  "              # whitespace only
    ws.cell(row=1, column=6).value = "Unused heading"     # heading with no data
    path = tmp_path / "wide.xlsx"
    wb.save(str(path))
    return str(path)


def test_only_columns_and_rows_with_data_are_read(tmp_path):
    parsed = bulk.read_workbook(_wide_file(tmp_path))
    assert parsed["headers"] == ["Ticket Ref", "Issue", "Logged On"]
    assert [r["n"] for r in parsed["rows"]] == [2, 4]
    assert parsed["rows"][1]["v"] == ["SD-2", "OTP not received", "15/11/2026"]
    assert parsed["dropped"] >= 3


def test_column_with_data_but_no_heading_is_kept(tmp_path):
    path = tmp_path / "noname.xlsx"
    path.write_bytes(_xlsx([["a", "x", "y"]], head=["Ref", None, "Last"]).getvalue())
    assert bulk.read_workbook(str(path))["headers"] == ["Ref", "Column B", "Last"]


def test_wide_file_upload_lists_only_used_columns(seeded, client, app, tmp_path):
    _allow(app)
    login(client, *EDITOR)
    with open(_wide_file(tmp_path), "rb") as fh:
        data = {"menu": _menu_id(app), "file": (io.BytesIO(fh.read()), "wide.xlsx")}
    resp = post(client, "/tools/bulk/new", data, page="/tools/bulk/new", content_type="multipart/form-data")
    uid = resp.headers["Location"].split("/")[-1]
    html = client.get("/tools/bulk/" + uid).get_data(as_text=True)
    assert "3 columns with data" in html and "empty columns ignored" in html
    html = client.get("/tools/bulk/%s/map" % uid).get_data(as_text=True)
    assert html.count("data-map-row=") == 3 and "</span> of 3 columns mapped" in html


def test_mapped_row_shows_mapped_and_green_arrow(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:2])
    _map(client, uid, action="save")
    html = client.get("/tools/bulk/%s/map" % uid).get_data(as_text=True)
    row0 = html[html.index('data-map-row="0"'):html.index('data-map-row="1"')]
    assert 'class="bu-arrow on"' in row0 and ">Mapped<" in row0 and "chip-resolved" in row0
    row7 = html[html.index('data-map-row="7"'):]
    assert 'class="bu-arrow "' in row7 and ">Skipped<" in row7
    # the picker itself carries map_<i>, so a field picked without the script still maps
    assert 'name="map_7" data-add-field' in html


def test_one_column_fills_several_fields(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:1])
    page = "/tools/bulk/%s/map" % uid
    data = {"map_0": "ref_no", "map_1": "ref_type", "map_2": "severity", "map_3": "status",
            "map_5": "detected_at", "primary": "0", "date_column": "5", "date_format": "dmy",
            "action": "save"}
    token_page = client.get(page).get_data(as_text=True)
    from .conftest import csrf_from

    payload = [("csrf_token", csrf_from(token_page))] + list(data.items()) + \
              [("map_4", "title"), ("map_4", "affected_service"), ("map_4", "impact_summary"), ("map_4", "")]
    from werkzeug.datastructures import MultiDict

    client.post(page, data=MultiDict(payload))
    with app.app_context():
        up = get_db().bulk_uploads.find_one()
        assert bulk.columns_of(up["mapping"])["Issue"] == ["title", "affected_service", "impact_summary"]
    html = client.get(page).get_data(as_text=True)
    row4 = html[html.index('data-map-row="4"'):html.index('data-map-row="5"')]
    assert row4.count('class="map-chip"') == 3


def test_mapping_kept_when_moving_between_steps(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:2])
    # leaving the mapping step through a link saves first, then continues to the link
    resp = _map(client, uid, {"goto": "/tools/bulk/" + uid}, action="save")
    assert resp.headers["Location"].endswith("/tools/bulk/" + uid)
    # back on step 1, Next keeps the mapping; so does the sidebar's Initiate upload
    post(client, "/tools/bulk/" + uid, {"action": "next"}, page="/tools/bulk/" + uid)
    html = client.get("/tools/bulk/%s/map" % uid).get_data(as_text=True)
    assert html.count('class="map-chip"') == 7
    html = client.get("/tools/bulk/new").get_data(as_text=True)
    assert "Continue where you left off" in html and "/tools/bulk/%s/map" % uid in html
    # lookup values are kept too, also when leaving the step through a link
    page = "/tools/bulk/%s/values" % uid
    html = client.get(page).get_data(as_text=True)
    fields = re.findall(r'name="lkf__(\d+)" value="([^"]+)"><input type="hidden" name="lkr__\d+" value="([^"]*)"', html)
    data = {"action": "save", "goto": "/tools/bulk/%s/map" % uid}
    for n, key, low in fields:
        data.update({"lkf__" + n: key, "lkr__" + n: low,
                     "lkv__" + n: {"wip": "in_progress", "high": "p1", "low": "p2"}.get(low, "")})
    resp = post(client, page, data, page=page)
    assert resp.headers["Location"].endswith("/map")
    html = client.get(page).get_data(as_text=True)
    assert "needs a value" not in html and "mapped by you" in html
    # a new file with the same columns keeps the mapping and the values
    post(client, "/tools/bulk/" + uid, {"file": (_xlsx(ROWS[:3]), "v2.xlsx")}, page="/tools/bulk/" + uid,
         content_type="multipart/form-data")
    with app.app_context():
        up = get_db().bulk_uploads.find_one()
        assert up["filename"] == "v2.xlsx" and len(up["mapping"]["columns"]) == 7 and up["mapping"]["lookups"]


def test_goto_must_stay_on_site(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:1])
    resp = _map(client, uid, {"goto": "//evil.example/x"}, action="save")
    assert resp.headers["Location"].endswith("/map")


def test_static_files_are_versioned(client):
    html = client.get("/login").get_data(as_text=True)
    assert re.search(r'/static/css/theme\.css\?v=\d+', html)


def test_import_numbers_follow_ticket_months(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    rows = [["SD-%d" % i, "Jira", "High", "Open", "Ticket %d" % i, "%02d/%02d/2026" % (i, 10 + i % 3), "", ""]
            for i in range(1, 10)]
    uid = _start(client, app, rows)
    _map(client, uid, {"fixed_severity": "p1"})
    with app.app_context():
        get_db().bulk_uploads.update_one({}, {"$set": {"mapping.lookups": {"severity": [["high", "p1"]]}}})
    post(client, "/tools/bulk/%s/validate" % uid, {"action": "validate"}, page="/my")
    assert "Import 9/9 tickets" in client.get("/tools/bulk/%s/validate" % uid).get_data(as_text=True)
    post(client, "/tools/bulk/%s/import" % uid, {}, page="/my")
    with app.app_context():
        nums = sorted(r["number"] for r in get_db().records.find({"bulk_id": {"$exists": True}}))
        assert [n[:5] for n in nums].count("10-26") == 3 and [n[:5] for n in nums].count("11-26") == 3
        assert {n.split("-")[-1] for n in nums if n.startswith("12-26")} == {"001", "002", "003"}


def test_calculated_fields_filled_from_imported_data(seeded, client, app):
    with app.app_context():
        sr = ScreenRepository(get_db())
        s = sr.by_slug("incident")
        sr.save_field(s, {"tab_id": s["tabs"][0]["id"], "label": "Time to Resolve", "control": "calculated",
                          "calc_a": "resolved_at", "calc_op": "-", "calc_b": "detected_at", "calc_unit": "minutes"})
        s = sr.by_slug("incident")
        assert "time_to_resolve" not in bulk.field_map(s)  # never mapped from Excel
    _allow(app)
    login(client, *EDITOR)
    head = ["Ticket Ref", "Prio", "Issue", "Logged On", "Resolved On"]
    rows = [["SD-1", "P1", "Card auth failing", "14/11/2026 09:00", "14/11/2026 10:30"],
            ["SD-2", "P1", "Still open", "15/11/2026 09:00", None]]
    data = {"menu": _menu_id(app), "file": (_xlsx(rows, head=head), "calc.xlsx")}
    uid = post(client, "/tools/bulk/new", data, page="/tools/bulk/new",
               content_type="multipart/form-data").headers["Location"].split("/")[-1]
    page = "/tools/bulk/%s/map" % uid
    post(client, page, {"map_0": "ref_no", "map_1": "severity", "map_2": "title", "map_3": "detected_at",
                        "map_4": "resolved_at", "primary": "0", "date_column": "3", "date_format": "dmy",
                        "action": "save"}, page=page)
    post(client, "/tools/bulk/%s/validate" % uid, {"action": "validate"}, page="/my")
    post(client, "/tools/bulk/%s/import" % uid, {}, page="/my")
    with app.app_context():
        got = {r["data"]["ref_no"]: r["data"].get("time_to_resolve") for r in get_db().records.find({"bulk_id": {"$exists": True}})}
    assert got == {"SD-1": 90, "SD-2": None}


def test_options_without_a_colour_get_one():
    from pulse.records import chip_class

    def field(key, label, *labels):
        return {"key": key, "label": label, "options": [{"value": l.lower(), "label": l, "color": ""} for l in labels]}
    status = field("status", "Status", "Open", "RCA In Progress", "Closed", "Closed without RCA", "On Hold", "Cancelled")
    assert [chip_class(status, v) for v in ("open", "rca in progress", "closed", "closed without rca", "on hold", "cancelled")] == \
        ["chip-c-indigo", "chip-c-amber", "chip-c-green", "chip-c-green", "chip-c-pink", "chip-c-grey"]
    sev = field("severity", "Severity", "P1-Critical", "P2-Major", "P3-Medium")
    assert [chip_class(sev, v) for v in ("p1-critical", "p2-major", "p3-medium")] == ["chip-c-red", "chip-c-amber", "chip-c-blue"]
    impact = field("sharing_impact", "Sharing Impact", "Major", "Minor", "No Impact")
    assert [chip_class(impact, v) for v in ("major", "minor", "no impact")] == ["chip-c-red", "chip-c-blue", "chip-c-grey"]
    kinds = field("ref_type", "Reference Type", "ITSM", "SNOW", "Remedy")
    got = [chip_class(kinds, v) for v in ("itsm", "snow", "remedy")]
    assert len(set(got)) == 3 and all(c.startswith("chip-c-") for c in got)
    # a colour picked in the builder still wins
    kinds["options"][0]["color"] = "red"
    assert chip_class(kinds, "itsm") == "chip-c-red"


def test_imported_tickets_show_coloured_chips(seeded, client, app):
    with app.app_context():
        sr = ScreenRepository(get_db())
        s = sr.by_slug("incident")
        f = next(x for x in s["fields"] if x["key"] == "ref_type")
        sr.save_field(s, dict(f, default="", options=[dict(o, color="") for o in f["options"]]), field_id=f["id"])
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:1])
    _map(client, uid, {"fixed_severity": "p1"})
    with app.app_context():
        get_db().bulk_uploads.update_one({}, {"$set": {"mapping.lookups": {"status": [["wip", "in_progress"]],
                                                                           "severity": [["high", "p1"]]}}})
    post(client, "/tools/bulk/%s/validate" % uid, {"action": "validate"}, page="/my")
    post(client, "/tools/bulk/%s/import" % uid, {}, page="/my")
    html = client.get("/m/list-incident").get_data(as_text=True)
    row = html[html.index("SD-1") - 2000:html.index("SD-1") + 2000]
    assert 'chip chip-c-' in row and "chip-jira" not in row


def test_mapping_pages_layout_hooks(seeded, client, app):
    _allow(app)
    login(client, *EDITOR)
    uid = _start(client, app, ROWS[:2])
    _map(client, uid, action="save")
    html = client.get("/tools/bulk/%s/map" % uid).get_data(as_text=True)
    assert 'class="table bu-table bu-fixed"' in html and 'td class="bu-chips-cell"' in html
    html = client.get("/tools/bulk/%s/values" % uid).get_data(as_text=True)
    assert 'class="bu-values"' in html and "data-lk " in html and "data-lk-state" in html
    assert 'data-auto="open"' in html  # "Open" in the file matches the Open option by name
