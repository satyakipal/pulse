"""Report builder as one flow: one report per period, the fixed layout, sections worked on
independently (owner, status, own save / generate / history), the whole report from sections."""
import re

import pytest
from werkzeug.datastructures import MultiDict

from pulse import features
from pulse import report_builder as rb
from pulse.db import get_db

from .conftest import change_admin_password, csrf_from, login, post
from .test_records import EDITOR
from .test_report_builder import NOV, _allow, data, get_doc  # noqa: F401  (fixture)


def _k(doc):
    """Index of the first section with KPI cards (the test data has one ticket type only)."""
    return next(i for i, s in enumerate(doc["sections"]) if (s.get("content") or {}).get("kpis"))


def test_one_report_per_period(data, app):
    with app.test_request_context():
        db = get_db()
        a = rb.create(db, "monthly", NOV, "editor1")
        b = rb.create(db, "monthly", rb.period("monthly", "2026-11"), "admin")
        assert b["_id"] == a["_id"] and b.get("existing")
        w1 = rb.create(db, "weekly", rb.period("weekly", "2026-11-04"), "editor1")
        w2 = rb.create(db, "weekly", rb.period("weekly", "2026-11-06"), "admin")   # same Mon–Sun week
        assert w1["_id"] == w2["_id"]
        c1 = rb.create(db, "custom", rb.period("custom", date_from="2026-11-01", date_to="2026-11-30"), "x")
        assert c1["_id"] == a["_id"]          # the same days as a custom range: still the Nov report
        c2 = rb.create(db, "custom", rb.period("custom", date_from="2026-11-01", date_to="2026-11-15"), "x")
        assert c2["_id"] != a["_id"]
        assert db.rb_reports.count_documents({"layout": {"$ne": True}}) == 3


def test_layout_is_the_fixed_skeleton(data, app):
    with app.test_request_context():
        db = get_db()
        lay = rb.get_layout(db)
        titles = [s["title"]["value"] for s in lay["sections"]]
        assert titles[0] == "Customer tickets" and "Tickets tally" in titles and "Operations dashboard – HSM" in titles
        assert "DTP partner system major incidents (P1)" in titles and titles[-1] == "Monthly release summary"
        p1 = lay["sections"][titles.index("DTP partner system major incidents (P1)")]
        assert p1["type"] == "incidents"
        assert {"key": "severity", "op": "is", "values": ["p1"]} in p1["config"]["filters"]
        doc = rb.create(db, "monthly", NOV, "editor1", sections=rb.layout_sections(db))
        assert [s["title"]["value"] for s in doc["sections"]] == titles
        assert all(s["state"] == "todo" and not s["owner"] for s in doc["sections"])
        assert all(s["layout_id"] for s in doc["sections"])
        assert rb.progress(doc) == {"total": len(titles), "generated": 0, "working": 0, "todo": len(titles)}


def test_sections_saved_independently(data, app):
    with app.test_request_context():
        db = get_db()
        doc = rb.create(db, "monthly", NOV, "editor1", sections=rb.layout_sections(db))
        a, b = rb.get(db, doc["_id"]), rb.get(db, doc["_id"])   # two people, two sections
        i = _k(a)
        j = next(n for n in range(len(a["sections"])) if n != i)
        sa, sb = a["sections"][i], b["sections"][j]
        rb.apply_form(sa, MultiDict({"k0_value": "999"}))
        rb.store_section(db, a, sa, "editor1", "edit", expect_rev=0)
        rb.apply_form(sb, MultiDict({"notes": "**B**"}))
        rb.store_section(db, b, sb, "admin", "edit", expect_rev=0)      # no clash: another section
        cur = rb.get(db, doc["_id"])
        assert cur["sections"][i]["content"]["kpis"][0]["value"]["value"] == "999"
        assert cur["sections"][j]["notes"] == "**B**"
        assert cur["sections"][i]["owner"] == "editor1" and cur["sections"][j]["owner"] == "admin"
        assert cur["sections"][i]["state"] == "working"
        # the same section saved by two people: the second is refused
        c = rb.get(db, doc["_id"])
        with pytest.raises(rb.BuilderError):
            rb.store_section(db, c, c["sections"][i], "admin", "stale", expect_rev=0)
        # history and restore per section
        hist = rb.section_versions(db, doc["_id"], sa["id"])
        assert [v["rev"] for v in hist] == [1, 0]
        cur = rb.get(db, doc["_id"])
        before = rb.section_version(db, doc["_id"], sa["id"], 0)["section"]["content"]["kpis"][0]["value"]["value"]
        rb.restore_section(db, cur, cur["sections"][i], 0, "editor1")
        assert rb.get(db, doc["_id"])["sections"][i]["content"]["kpis"][0]["value"]["value"] == before != "999"


def test_generate_section_and_compiled_report(data, app):
    with app.test_request_context():
        db = get_db()
        doc = rb.create(db, "monthly", NOV, "editor1", sections=rb.layout_sections(db))
        i = _k(doc)
        s = doc["sections"][i]
        rb.apply_form(s, MultiDict({"k0_value": "111"}))
        rb.generate_section(db, doc, s, "editor1", expect_rev=0)
        doc = rb.get(db, doc["_id"])
        s = doc["sections"][i]
        assert s["state"] == "generated" and s["final"]["n"] == 1 and not rb.changed_since_generated(s)
        rb.apply_form(s, MultiDict({"k0_value": "222"}))
        rb.store_section(db, doc, s, "admin", "edit", expect_rev=s["rev"], touch=False)
        assert rb.changed_since_generated(s)
        whole = rb.compiled(rb.get(db, doc["_id"]))
        assert whole["sections"][i]["content"]["kpis"][0]["value"]["value"] == "111"   # generated version
        html = rb.render_html(whole)
        assert not re.search(r"source|data from|maintained by", html, re.I)
        from pulse.rb_pdf import build_pdf

        assert build_pdf(whole)[:5] == b"%PDF-"
        assert rb.progress(rb.get(db, doc["_id"]))["generated"] == 1


def test_grid_rows_reach_the_layout(data, app):
    with app.test_request_context():
        db = get_db()
        doc = rb.create(db, "monthly", NOV, "editor1", sections=rb.layout_sections(db))
        g = next(s for s in doc["sections"] if s["type"] == "grid")
        rb.add_row(g, "grid")
        rb.apply_form(g, MultiDict({"t_grid_r0_c1": "HSM-9"}))
        rb.store_section(db, doc, g, "editor1", "edit")
        rb.sync_layout_grid(db, doc, g)
        dec = rb.create(db, "monthly", rb.period("monthly", "2026-12"), "editor1", sections=rb.layout_sections(db))
        g2 = next(s for s in dec["sections"] if s["type"] == "grid")
        assert g2["content"]["tables"]["grid"]["rows"][0]["cells"][1]["value"] == "HSM-9"


def test_pages_one_flow(data, client, app):
    _allow(app)
    login(client, *EDITOR)
    page = client.get("/tools/reports/new").get_data(as_text=True)
    assert "Start from" not in page and "one report per period" in page
    token = csrf_from(page)
    r = client.post("/tools/reports/new", data={"csrf_token": token, "kind": "monthly", "month": "2026-11"})
    url = r.headers["Location"]
    r2 = client.post("/tools/reports/new", data={"csrf_token": token, "kind": "monthly", "month": "2026-11"},
                     follow_redirects=True)
    assert "There is already a report for Nov 2026" in r2.get_data(as_text=True)
    with app.app_context():
        db = get_db()
        assert db.rb_reports.count_documents({"layout": {"$ne": True}}) == 1
        doc = db.rb_reports.find_one({"layout": {"$ne": True}})
        assert doc["sections"] == []          # ticket types start empty (no template saved yet)
        secs = rb.layout_sections(db)         # reports made before ticket types keep their sections
        for x in secs:
            x["content"] = rb.fill(db, x, NOV)
        db.rb_reports.update_one({"_id": doc["_id"]}, {"$set": {"sections": secs}})
        doc = db.rb_reports.find_one({"_id": doc["_id"]})
    overview = client.get(url).get_data(as_text=True)
    assert "Incident Management" in overview and "Not started" in overview and "Download PDF" in overview
    assert "Sections from the earlier layout" in overview and "Customer tickets" in overview
    assert "Settings" not in overview
    i = _k(doc)
    sid = doc["sections"][i]["id"]
    sec = "/tools/reports/%s/s/%s" % (doc["_id"], sid)
    html = client.get(sec).get_data(as_text=True)
    assert "Generate section" in html and 'name="owner"' in html and 'name="rev"' in html
    assert client.get(sec + "/settings").status_code == 403          # settings live on the layout
    client.post(sec, data={"csrf_token": token, "rev": "0", "action": "save", "k0_value": "42"})
    client.post(sec, data={"csrf_token": token, "rev": "0", "action": "save", "k0_value": "43"})   # stale
    doc = get_doc(app, doc["_id"])
    s = doc["sections"][i]
    assert s["content"]["kpis"][0]["value"]["value"] == "42" and s["owner"] == "editor1" and s["state"] == "working"
    client.post(sec, data={"csrf_token": token, "rev": str(s["rev"]), "action": "owner", "owner": "admin"})
    doc = get_doc(app, doc["_id"])
    assert doc["sections"][i]["owner"] == "admin"
    client.post(sec, data={"csrf_token": token, "rev": str(doc["sections"][i]["rev"]), "action": "generate"})
    doc = get_doc(app, doc["_id"])
    assert doc["sections"][i]["state"] == "generated"
    view = client.get("/tools/reports/%s/view" % doc["_id"]).get_data(as_text=True)
    assert "Customer tickets" in view and "ticket types marked complete" in view
    pdf = client.get("/tools/reports/%s/pdf" % doc["_id"])
    assert pdf.status_code == 200 and pdf.data[:5] == b"%PDF-"
    hist = client.get("/tools/reports/%s/s/%s/versions/1" % (doc["_id"], sid))
    assert hist.status_code == 200
    assert client.get("/tools/reports/layout").status_code == 403    # layout: Super Admin only
    lst = client.get("/tools/reports").get_data(as_text=True)
    assert "Nov 2026" in lst and "0/1 complete" in lst
    # viewers with the Reports feature can read the report
    post(client, "/logout", page="/")
    login(client, "viewer1", "Viewer#2026x")
    assert client.get("/tools/reports/%s/view" % doc["_id"]).status_code == 403
    with app.app_context():
        features.save_roles(get_db(), "reports", ["viewer"], "admin")
    assert client.get("/tools/reports/%s/view" % doc["_id"]).status_code == 200
    assert doc["title"] in client.get("/reports").get_data(as_text=True)


def test_drafts_can_be_deleted_by_anyone_with_access(data, client, app):
    _allow(app)
    with app.app_context():
        doc = rb.create(get_db(), "monthly", NOV, "someone_else", sections=[])
    login(client, *EDITOR)
    token = csrf_from(client.get("/tools/reports").get_data(as_text=True))
    assert client.post("/tools/reports/%s/delete" % doc["_id"], data={"csrf_token": token}).status_code == 302
    with app.app_context():
        assert get_db().rb_reports.count_documents({"layout": {"$ne": True}}) == 0
        done = rb.create(get_db(), "monthly", NOV, "someone_else", sections=[])
        get_db().rb_reports.update_one({"_id": done["_id"]}, {"$set": {"state": "complete"}})
    assert client.post("/tools/reports/%s/delete" % done["_id"], data={"csrf_token": token}).status_code == 403
    post(client, "/logout", page="/")
    change_admin_password(client)
    token = csrf_from(client.get("/tools/reports").get_data(as_text=True))
    assert client.post("/tools/reports/%s/delete" % done["_id"], data={"csrf_token": token}).status_code == 302
