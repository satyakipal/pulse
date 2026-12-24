"""Tools > Ticket reports: one report per ticket, sections (fields, paragraphs, pasted images,
CSV tables), templates, complete states, preview and Word / PDF downloads in two styles."""
import io
import re

from PIL import Image
from werkzeug.datastructures import MultiDict

from pulse import features
from pulse import ticket_reports as tr
from pulse.db import get_db
from pulse.tr_export import build

from .conftest import csrf_from, login, post
from .test_records import EDITOR
from .test_report_builder import data  # noqa: F401  (fixture)

CSV = b"Flow,Count\nFailed push,\"6,331\"\nBatch flow,1328\n"


def _png(w=120, h=60, color=(83, 58, 253)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), color).save(out, "PNG")
    return out.getvalue()


def _allow(app, roles=("editor",)):
    with app.app_context():
        features.save_roles(get_db(), "ticket_reports", list(roles), "admin")


def test_model_sections_templates_and_exports(data, app, tmp_path):
    root = str(tmp_path)
    with app.test_request_context():
        db = get_db()
        parent = data["parent"]
        assert [str(t["_id"]) for t in tr.ticket_types(db)] == [str(parent["_id"])]
        rec = tr.find_ticket(db, str(parent["_id"]), "11-26-im-003")
        assert rec and rec["number"] == "11-26-IM-003"
        assert tr.find_ticket(db, str(parent["_id"]), "nope") is None
        rep = tr.create(db, parent, rec, "editor1")
        assert tr.create(db, parent, rec, "admin").get("existing")          # one report per ticket
        assert tr.report_state(rep) == "todo"
        sec = tr.add_section(db, rep, "Summary", "Incident summary", "editor1")
        choices = tr.field_choices(db.screens.find_one({"_id": rec["screen_id"]}))
        keys = [k for k, _ in choices]
        assert "title" in keys and "_number" in keys and keys.index("_number") > keys.index("title")
        tr.apply_form(sec, MultiDict([("fields_shown", "1"), ("fields", "title"), ("fields", "severity"),
                                      ("fields", "_number"), ("fields_order", "severity,_number,title"),
                                      ("title", "Incident summary")]), choices)
        assert sec["fields"] == ["severity", "_number", "title"]
        p = tr.add_paragraph(sec)
        tr.apply_form(sec, MultiDict({"p_%s_title" % p["id"]: "Root cause", "p_%s_text" % p["id"]: "**Link** full\n- one"}),
                      choices)
        im = tr.add_image(root, rep, sec, "shot.webp", _png())
        assert im["file"].endswith(".png") and im["w"] == 120
        t = tr.add_table(sec, "Flows", "flows.csv", CSV)
        assert t["head"] == ["Flow", "Count"] and t["rows"][0] == ["Failed push", "6,331"]
        try:
            tr.add_image(root, rep, sec, "x.png", b"not an image")
            assert False
        except tr.ReportError as exc:
            assert "not an image" in str(exc)
        tr.store_section(db, rep, sec, "editor1")
        rows = tr.field_rows(db, rep, tr.get(db, rep["_id"])["sections"][0])
        assert rows[1] == ("Ticket number", "11-26-IM-003") and rows[2][1] == "Ticket 3"
        # complete: every section first
        rep = tr.get(db, rep["_id"])
        try:
            tr.mark_report(db, rep, True, "editor1")
            assert False
        except tr.ReportError:
            pass
        tr.store_section(db, rep, rep["sections"][0], "editor1", state="complete")
        tr.mark_report(db, rep, True, "editor1")
        assert tr.get(db, rep["_id"])["state"] == "complete"
        # exports: both kinds, both styles
        doc = tr.printable(db, tr.get(db, rep["_id"]))
        assert doc["sections"][0]["title"] == "Incident summary" and doc["sections"][0]["images"]
        for style in ("pulse", "formal"):
            pdf = build(doc, "pdf", style, root)
            assert pdf[:5] == b"%PDF-"
            docx = build(doc, "docx", style, root)
            from docx import Document

            d = Document(io.BytesIO(docx))
            text = "\n".join(p_.text for p_ in d.paragraphs)
            assert "Incident summary" in text and "Root cause" in text and "Link full" in text
            assert len(d.inline_shapes) >= 2          # logo + the image
            assert any(c.text == "Failed push" for tb in d.tables for row in tb.rows for c in row.cells)
        # template: structure only, reused for another ticket
        tpl, replaced = tr.save_template(db, tr.get(db, rep["_id"]), "Incident std", "editor1")
        assert not replaced and tpl["sections"][0]["paragraphs"] == ["Root cause"] and tpl["sections"][0]["tables"] == ["Flows"]
        assert tr.save_template(db, tr.get(db, rep["_id"]), "incident STD", "editor1")[1]   # same name: replaced
        other = tr.find_ticket(db, str(parent["_id"]), "11-26-IM-004")
        rep2 = tr.create(db, parent, other, "admin", str(tpl["_id"]))
        s2 = rep2["sections"][0]
        assert s2["fields"] == ["severity", "_number", "title"] and s2["paragraphs"][0]["text"] == ""
        assert s2["tables"][0]["head"] == [] and not s2["images"]
        assert tr.printable(db, rep2)["sections"][0]["tables"] == []        # empty table left out
        tr.delete(db, rep, root)
        assert tr.get(db, rep["_id"]) is None


def test_csv_parsing():
    head, rows = tr.parse_csv("A;B\n1;2\n\n3\n".encode("utf-8"))
    assert head == ["A", "B"] and rows == [["1", "2"], ["3", ""]]
    head, _ = tr.parse_csv("\ufeffName\tValue\nx\ty\n".encode("utf-8"))
    assert head == ["Name", "Value"]
    for bad in (b"", b"\n\n"):
        try:
            tr.parse_csv(bad)
            assert False
        except tr.ReportError:
            pass


def test_pages(data, client, app):
    login(client, *EDITOR)
    assert client.get("/tools/ticket-reports").status_code == 403
    _allow(app)
    page = client.get("/tools/ticket-reports").get_data(as_text=True)
    assert "New report" in page and "Ticket reports" in client.get("/").get_data(as_text=True)
    token = csrf_from(page)
    pid = str(data["parent"]["_id"])
    look = client.get("/tools/ticket-reports/lookup?parent_id=%s&q=11-26-IM-003" % pid).get_json()
    assert look["found"] and look["number"] == "11-26-IM-003"
    r = client.post("/tools/ticket-reports/new", data={"csrf_token": token, "parent_id": pid, "ticket": "nope"},
                    follow_redirects=True)
    assert "No Incident" in r.get_data(as_text=True)
    url = client.post("/tools/ticket-reports/new", data={"csrf_token": token, "parent_id": pid,
                                                         "ticket": "11-26-IM-003"}).headers["Location"]
    rid = url.rstrip("/").split("/")[-1]
    rep_page = client.get(url).get_data(as_text=True)
    assert "No sections yet" in rep_page and "tr-dl-dialog" in rep_page and "Save as template" in rep_page
    r = client.post(url, data={"csrf_token": token, "action": "add", "name": "Summary", "title": "Incident summary"})
    sec_url = r.headers["Location"]
    sid = sec_url.rstrip("/").split("/")[-1]
    html = client.get(sec_url).get_data(as_text=True)
    assert "Fields to show" in html and "Paste a screenshot" in html and "Tables from CSV" in html
    form = {"csrf_token": token, "rev": "0", "action": "upload", "name": "Summary", "title": "Incident summary",
            "fields_shown": "1", "fields": ["title", "severity"], "fields_order": "severity,title",
            "images": (io.BytesIO(_png()), "screenshot-1.png"),
            "csv_new_title": "Flows", "csv_new": (io.BytesIO(CSV), "flows.csv")}
    r = client.post(sec_url, data=form, content_type="multipart/form-data")
    assert r.status_code == 302
    with app.app_context():
        s = tr.get(get_db(), rid)["sections"][0]
    assert s["fields"] == ["severity", "title"] and len(s["images"]) == 1 and s["tables"][0]["title"] == "Flows"
    iid = s["images"][0]["id"]
    img = client.get("/tools/ticket-reports/%s/img/%s" % (rid, iid))
    assert img.status_code == 200 and img.data[:4] == b"\x89PNG"
    r = client.post(sec_url, data={"csrf_token": token, "rev": str(s["rev"]), "action": "addpara"})
    with app.app_context():
        s = tr.get(get_db(), rid)["sections"][0]
    pid_ = s["paragraphs"][0]["id"]
    client.post(sec_url, data={"csrf_token": token, "rev": str(s["rev"]), "action": "complete",
                               "p_%s_title" % pid_: "Notes", "p_%s_text" % pid_: "All **good**",
                               "i_%s_caption" % iid: "Alert timeline"})
    with app.app_context():
        s = tr.get(get_db(), rid)["sections"][0]
    assert s["state"] == "complete" and s["paragraphs"][0]["title"] == "Notes" and s["images"][0]["caption"] == "Alert timeline"
    stale = client.post(sec_url, data={"csrf_token": token, "rev": "0", "action": "save"}, follow_redirects=True)
    assert "Someone else saved" in stale.get_data(as_text=True)
    view = client.get("/tools/ticket-reports/%s/view?style=formal" % rid).get_data(as_text=True)
    assert "TICKET REPORT" in view and "Alert timeline" in view and "<strong>good</strong>" in view
    one = client.get("/tools/ticket-reports/%s/view?sid=%s" % (rid, sid)).get_data(as_text=True)
    assert "Section preview" in one
    for kind, magic in (("pdf", b"%PDF-"), ("docx", b"PK")):
        d = client.get("/tools/ticket-reports/%s/download?kind=%s&style=pulse" % (rid, kind))
        assert d.status_code == 200 and d.data[:len(magic)] == magic
        assert "11-26-IM-003-report." + kind in d.headers["Content-Disposition"]
    client.post(url, data={"csrf_token": token, "action": "complete"})
    assert "Reopen report" in client.get(url).get_data(as_text=True)
    client.post(url, data={"csrf_token": token, "action": "save_tpl", "tpl_name": "Std"})
    lst = client.get("/tools/ticket-reports").get_data(as_text=True)
    assert "Template: Std" in lst and re.search(r"11-26-IM-003", lst)
    # one report per ticket: starting again opens it
    r = client.post("/tools/ticket-reports/new", data={"csrf_token": token, "parent_id": pid, "ticket": "11-26-IM-003"},
                    follow_redirects=True)
    assert "already has a report" in r.get_data(as_text=True)
    # a complete report can be deleted by a Super Admin only
    assert client.post("/tools/ticket-reports/%s/delete" % rid, data={"csrf_token": token}).status_code == 403
    assert "Only a Super Admin can delete it" in client.get(url).get_data(as_text=True)
    client.post(url, data={"csrf_token": token, "action": "reopen"})
    client.post("/tools/ticket-reports/%s/delete" % rid, data={"csrf_token": token})
    with app.app_context():
        assert get_db().ticket_reports.count_documents({}) == 0
    post(client, "/logout", page="/")


def test_fields_are_read_live_from_every_screen_of_the_ticket_type(data, app):
    """A field added later in Portal Management (any type, any screen of the ticket type) is offered."""
    from pulse.screens import ScreenRepository

    with app.test_request_context():
        db = get_db()
        parent = data["parent"]
        rec = tr.find_ticket(db, str(parent["_id"]), "11-26-IM-003")
        sr = ScreenRepository(db)
        own = db.screens.find_one({"_id": rec["screen_id"]})
        sr.save_field(own, {"tab_id": own["tabs"][0]["id"], "label": "Vendor Ticket", "control": "text"})
        sr.save_field(db.screens.find_one({"_id": rec["screen_id"]}),
                      {"tab_id": own["tabs"][0]["id"], "label": "Timeline", "control": "table",
                       "columns": [{"label": "When", "control": "text"}]})
        rep = tr.create(db, parent, rec, "editor1")
        labels = [l for _, l in tr.field_choices(tr.ticket_screen(db, rec, rep["parent_id"]))]
        assert "Vendor Ticket" in labels and "Timeline" in labels
        assert "Vendor Ticket" in [l for _, l in tr.field_choices(tr.ticket_screen(db, rec))]


def test_table_columns_picked_and_ordered(data, app, tmp_path):
    """Table fields and CSV tables print the ticked columns, in the order picked, in every output."""
    from docx import Document

    from pulse.screens import ScreenRepository, clean_columns

    with app.test_request_context():
        db = get_db()
        parent = data["parent"]
        rec = tr.find_ticket(db, str(parent["_id"]), "11-26-IM-003")
        own = db.screens.find_one({"_id": rec["screen_id"]})
        ScreenRepository(db).save_field(own, {
            "tab_id": own["tabs"][0]["id"], "label": "Affected parts", "control": "table",
            "columns": clean_columns(["Service", "Impact", "Team"], [""] * 3, ["text"] * 3, [""] * 3, [])})
        rep = tr.create(db, parent, rec, "editor1")
        screen = tr.ticket_screen(db, rec, rep["parent_id"])
        tables, choices = tr.table_fields(screen), tr.field_choices(screen)
        key = next(k for k, f in tables.items() if f["label"] == "Affected parts")
        db.records.update_one({"_id": rec["_id"]}, {"$set": {"data." + key: [
            {"service": "Billing", "impact": "Full", "team": "Core"}, {"service": "SMS", "impact": "", "team": "Msg"}]}})
        sec = tr.add_section(db, rep, "Summary", "Summary", "editor1")
        t = tr.add_table(sec, "Flows", "f.csv", b"A,B,C\n1,2,3\n")

        def form(cols, csv_cols):
            return MultiDict([("fields_shown", "1"), ("fields", "title"), ("fields", key), ("fields", "severity"),
                              ("fields_order", "title,%s,severity" % key), ("tc_%s_shown" % key, "1"),
                              ("cc_%s_shown" % t["id"], "1")] + [("tc_" + key, c) for c in cols]
                             + [("cc_" + t["id"], c) for c in csv_cols])

        def saved():
            tr.store_section(db, rep, sec, "editor1")
            return tr.printable(db, tr.get(db, rep["_id"]))

        tr.apply_form(sec, form(["service", "impact", "team"], "012"), choices, tables)
        assert not sec["table_cols"] and not t["cols"]            # everything, so new columns show too
        assert saved()["sections"][0]["fields"][1]["rows"][1] == ["SMS", "", "Msg"]     # blanks keep their place
        tr.apply_form(sec, form(["team", "service", "nope"], ["2", "0", "9", "x"]), choices, tables)
        doc = saved()
        rows, table, rest = doc["sections"][0]["fields"]
        assert rows["rows"][0][0] == "Title" and rest["rows"][0][0] == "Severity"       # chosen field order kept
        assert table["head"] == ["Team", "Service"] and table["rows"] == [["Core", "Billing"], ["Msg", "SMS"]]
        assert doc["sections"][0]["tables"][0]["rows"] == [["3", "1"]]
        for style in ("pulse", "formal"):
            assert build(doc, "pdf", style, str(tmp_path))[:5] == b"%PDF-"
            d = Document(io.BytesIO(build(doc, "docx", style, str(tmp_path))))
            got = [[[c.text for c in r.cells] for r in x.rows] for x in d.tables]
            assert [["Team", "Service"], ["Core", "Billing"], ["Msg", "SMS"]] in got
            assert [["C", "A"], ["3", "1"]] in got
        tr.apply_form(sec, form([], []), choices, tables)         # none ticked: the choice stays
        assert sec["table_cols"][key] == ["team", "service"] and t["cols"] == [2, 0]
        # a template carries the choice; a CSV with another layout finds its columns by header
        tpl, _ = tr.save_template(db, tr.get(db, rep["_id"]), "T", "editor1")
        s2 = tr.from_template(tpl, screen)[0]
        assert s2["table_cols"][key] == ["team", "service"]
        for x in (tr.replace_table(s2, s2["tables"][0]["id"], "g.csv", b"C,X,A\n3,9,1\n"),
                  tr.replace_table(sec, t["id"], "g.csv", b"C,X,A\n3,9,1\n")):
            assert tr.csv_printed(x)["head"] == ["C", "A"] and tr.csv_printed(x)["rows"] == [["3", "1"]]
        # picked columns that no longer exist: back to all
        sec["table_cols"][key] = ["gone"]
        assert len(tr.picked_columns(sec, tables[key])) == 3
