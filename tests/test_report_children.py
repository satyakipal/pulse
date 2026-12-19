"""Report builder by ticket type: each ticket type (child) has its own time range, sections built
from a query, a template reused by the next report, and a complete / in progress / not started state."""
import re
from datetime import date

from werkzeug.datastructures import MultiDict

from pulse import report_builder as rb
from pulse.db import get_db

from .conftest import csrf_from, login
from .test_records import EDITOR
from .test_report_builder import NOV, _allow, data, get_doc  # noqa: F401  (fixture)


def _numbers(sec):
    return sorted(r["number"] for r in sec["content"]["tables"]["tickets"]["rows"])


def test_child_sections_query_range_template(data, app):
    with app.test_request_context():
        db = get_db()
        pid = str(data["parent"]["_id"])
        assert [str(k["_id"]) for k in rb.children(db)] == [pid]
        doc = rb.create(db, "monthly", NOV, "editor1")
        assert doc["sections"] == [] and rb.child_info(doc, pid)["state"] == "todo"
        sec = rb.add_section(db, doc, pid, "P1 tickets", "editor1")
        assert rb.child_info(doc, pid)["state"] == "working"
        sec["config"]["query"] = {"date_key": "created", "conditions": [{"key": "severity", "op": "is", "values": ["p1"]}]}
        assert rb.rerun_section(db, doc, sec) == 2
        assert _numbers(sec) == ["11-26-IM-003", "11-26-IM-004"]
        sec["content"]["tables"]["tickets"]["rows"][0]["note"] = "Keep me"
        rb.store_section(db, doc, sec, "editor1", "Edited")
        # one time range for the ticket type: every section runs again with it, notes kept
        doc = rb.get(db, doc["_id"])
        assert rb.set_child_range(db, doc, pid, date(2026, 10, 1), date(2026, 11, 30), "editor1") == 1
        doc = rb.get(db, doc["_id"])
        sec = rb.child_sections(doc, pid)[0]
        assert _numbers(sec) == ["11-26-IM-002", "11-26-IM-003", "11-26-IM-004", "11-26-IM-007"]
        assert next(r for r in sec["content"]["tables"]["tickets"]["rows"] if r["number"] == "11-26-IM-003")["note"] == "Keep me"
        assert rb.child_info(doc, pid)["custom_range"]
        # refresh keeps the tickets, re-reads their cells
        rb.refresh_section(db, doc, sec, "editor1")
        assert len(rb.get(db, doc["_id"])["sections"][0]["content"]["tables"]["tickets"]["rows"]) == 4
        # template: next month's report starts with the section, run for December
        assert rb.save_child_template(db, doc, pid, "editor1") == 1
        dec = rb.create(db, "monthly", rb.period("monthly", "2026-12"), "admin")
        secs = rb.child_sections(dec, pid)
        assert [x["title"]["value"] for x in secs] == ["P1 tickets"] and _numbers(secs[0]) == ["11-26-IM-006"]
        assert secs[0]["config"]["query"]["conditions"][0]["values"] == ["p1"]
        # complete / reopen; the report is complete when every ticket type is
        rb.mark_child(db, doc, pid, True, "editor1")
        doc = rb.get(db, doc["_id"])
        assert rb.child_info(doc, pid)["state"] == "complete" and doc["state"] == "complete"
        assert rb.child_progress(db, doc) == {"total": 1, "complete": 1, "working": 0, "todo": 0}
        rb.mark_child(db, doc, pid, False, "editor1")
        assert rb.get(db, doc["_id"])["state"] == "draft"
        view = rb.ordered(db, doc, pid)
        assert [x["child_name"] for x in view["sections"]] == [data["parent"]["name"]]
        rb.remove_section(db, doc, sec["id"], "editor1")
        assert rb.get(db, doc["_id"])["sections"] == []


def test_child_pages(data, client, app):
    _allow(app)
    login(client, *EDITOR)
    token = csrf_from(client.get("/tools/reports/new").get_data(as_text=True))
    url = client.post("/tools/reports/new", data={"csrf_token": token, "kind": "monthly", "month": "2026-11"}).headers["Location"]
    rid = url.rstrip("/").split("/")[-1]
    pid = str(data["parent"]["_id"])
    overview = client.get(url).get_data(as_text=True)
    assert data["parent"]["name"] in overview and "Not started" in overview and "Report layout" not in overview
    child = "/tools/reports/%s/c/%s" % (rid, pid)
    page = client.get(child).get_data(as_text=True)
    assert "+ Add section" in page and "Time range" in page and "Mark complete" in page
    r = client.post(child, data={"csrf_token": token, "action": "add", "title": "Closed in Nov"})
    assert "/find/tickets" in r.headers["Location"]
    with app.app_context():
        doc = get_db().rb_reports.find_one({})
    sid = doc["sections"][0]["id"]
    find = "/tools/reports/%s/s/%s/find/tickets" % (rid, sid)
    html = client.get(find).get_data(as_text=True)
    assert "Section query" in html and 'name="from"' not in html          # the ticket type's range, fixed
    qs = "run=1&date_key=created&c0_key=severity&c0_op_severity=is&c0_v_severity=p1&cols=number&cols=title"
    res = client.get(find + "?" + qs).get_data(as_text=True)
    assert "2 tickets found" in res and "11-26-IM-005" not in res
    ids = re.findall(r'name="pick" value="([0-9a-f]{24})"', res)
    client.post(find, data={"csrf_token": token, "rev": str(doc["sections"][0]["rev"]), "qs": qs, "pick": ids[:1]})
    doc = get_doc(app, doc["_id"])
    s = doc["sections"][0]
    assert s["config"]["query"] == {"date_key": "created",
                                   "conditions": [{"key": "severity", "op": "is", "values": ["p1"]}]}
    assert len(s["content"]["tables"]["tickets"]["rows"]) == 1
    sec_page = client.get("/tools/reports/%s/s/%s" % (rid, sid)).get_data(as_text=True)
    assert "Query: change or add tickets" in sec_page and "Generate section" not in sec_page
    assert "Delete section" in sec_page and "+ Add column" in sec_page
    # the query was kept: the find page opens with it
    again = client.get(find).get_data(as_text=True)
    assert re.search(r'value="p1"\s+checked', again)
    # template, complete, view, pdf
    client.post(child, data={"csrf_token": token, "action": "save_tpl"})
    client.post(child, data={"csrf_token": token, "action": "complete"})
    assert "Complete" in client.get(url).get_data(as_text=True)
    view = client.get("/tools/reports/%s/view?child=%s" % (rid, pid)).get_data(as_text=True)
    assert "Closed in Nov" in view and "not marked complete" not in view
    pdf = client.get("/tools/reports/%s/pdf?child=%s" % (rid, pid))
    assert pdf.status_code == 200 and pdf.data[:5] == b"%PDF-"
    assert client.get("/tools/reports/%s/view?child=000000000000000000000000" % rid).status_code == 404
    # next month starts from the template
    dec = client.post("/tools/reports/new", data={"csrf_token": token, "kind": "monthly", "month": "2026-12"})
    with app.app_context():
        d = get_db().rb_reports.find_one({"period.label": "Dec 2026"})
    assert [x["title"]["value"] for x in d["sections"]] == ["Closed in Nov"] and dec.status_code == 302
    # delete a section from the ticket type page
    client.post(child, data={"csrf_token": token, "action": "delete:%s" % sid})
    assert get_doc(app, doc["_id"])["sections"] == []


def test_notes_toggle_and_slide_pdf(data, client, app):
    from pulse.rb_pdf import SLIDE, build_pdf

    with app.test_request_context():
        db = get_db()
        pid = str(data["parent"]["_id"])
        doc = rb.create(db, "monthly", NOV, "editor1")
        sec = rb.add_section(db, doc, pid, "P1", "editor1")
        assert sec["content"]["tables"]["tickets"]["keys"][:2] == ["number", "field:title"]
        rb.rerun_section(db, doc, sec)
        sec["content"]["tables"]["tickets"]["rows"][0]["note"] = "Secret note"
        sec["notes"] = "Section notes"
        rb.apply_form(sec, MultiDict({"include_notes_shown": "1"}))     # box unticked
        assert sec["include_notes"] is False
        out = rb.compiled(dict(doc, sections=[sec]))["sections"][0]
        assert out["notes"] == "" and out["content"]["tables"]["tickets"]["notes"] is False
        assert sec["content"]["tables"]["tickets"]["rows"][0]["note"] == "Secret note"     # kept, just not shown
        html = rb.render_html(rb.compiled(dict(doc, sections=[sec])))
        assert "Secret note" not in html and "Notes</th>" not in html
        rb.apply_form(sec, MultiDict({"include_notes_shown": "1", "include_notes": "1"}))
        assert "Secret note" in rb.render_html(rb.compiled(dict(doc, sections=[sec])))
        assert SLIDE == (190.5, 338.67)
        assert build_pdf(rb.compiled(dict(doc, sections=[sec])))[:5] == b"%PDF-"
