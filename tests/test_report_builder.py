"""Report builder: periods, filling from data, edits kept on refresh, Markdown, timeline,
versions, final report (clean HTML and PDF), pages and access."""
import re
from datetime import date, datetime, timezone

import pytest
from werkzeug.datastructures import MultiDict

from pulse import features
from pulse import report_builder as rb
from pulse.db import get_db

from .conftest import change_admin_password, csrf_from, login, post
from .test_records import EDITOR

UTC = timezone.utc
NOV = rb.period("monthly", "2026-11")


def _rec(db, screen, n, created, status="open", closed=None, category="application", severity="p1",
         title="Ticket", comments=None, updated=None):
    doc = {"screen_id": screen["_id"], "number": "11-26-IM-%03d" % n, "created_at": created,
           "updated_at": updated or created, "closed_at": closed, "created_by": "editor1", "owner": "editor1",
           "sgroup": "closed" if closed else "open",
           "data": {"title": "%s %d" % (title, n), "status": status, "category": category, "severity": severity},
           "comments": comments or [], "history": []}
    return db.records.insert_one(doc).inserted_id


@pytest.fixture
def data(seeded, app):
    """A handful of incidents around November 2026 (GST)."""
    with app.app_context():
        db = get_db()
        s = seeded
        d = lambda y, m, dd, h=12: datetime(y, m, dd, h, tzinfo=UTC)  # noqa: E731
        _rec(db, s, 1, d(2026, 9, 10), category="network")                                   # open, old (>30 days)
        _rec(db, s, 2, d(2026, 10, 5), status="closed", closed=d(2026, 11, 3))               # closed in Nov
        _rec(db, s, 3, d(2026, 11, 2), category="database",
             comments=[{"id": "c1", "at": d(2026, 11, 4), "by": "editor1", "text": "Fix deployed (DVT-5278)."},
                       {"id": "c2", "at": d(2026, 10, 1), "by": "admin", "text": "Older note"}])       # new in Nov, open
        _rec(db, s, 4, d(2026, 11, 20), status="resolved", closed=d(2026, 11, 25), updated=d(2026, 11, 25))
        _rec(db, s, 5, d(2026, 11, 28), severity="p2")                                       # new, 2 days old
        _rec(db, s, 6, d(2026, 12, 2))                                                       # after the period
        _rec(db, s, 7, d(2026, 10, 15))                                                      # new in Oct
        parent = db.menus.find_one({"parent_id": None})
        return {"parent": parent, "screen": s}


def _section(app, type_, **cfg):
    with app.app_context():
        db = get_db()
        parent = db.menus.find_one({"parent_id": None})
        c = rb.default_config(db, type_, parent["_id"])
        c.update(cfg)
        s = rb.new_section(db, type_, "Incidents", c)
        s["content"] = rb.fill(db, s, NOV)
        return s


# ------------------------------------------------------------------ periods
def test_periods():
    p = rb.period("monthly", "2026-11")
    assert p["label"] == "Nov 2026" and p["prev_label"] == "Oct 2026" and p["days"] == 30
    assert p["start"] == datetime(2026, 10, 31, 20, tzinfo=UTC)  # 1 Nov 00:00 GST
    assert p["end"] == datetime(2026, 11, 30, 20, tzinfo=UTC)
    w = rb.period("weekly", "2026-12-10")
    assert w["label"] == "7–13 Dec 2026" and w["prev_label"] == "30 Nov – 6 Dec 2026"
    c = rb.period("custom", date_from="2026-12-01", date_to="2026-12-15")
    assert c["days"] == 15 and c["prev_label"] == "16–30 Nov 2026"
    last = rb.period("monthly", today=date(2027, 1, 3))
    assert last["label"] == "Dec 2026"
    assert rb.period("weekly", today=date(2026, 12, 19))["label"] == "7–13 Dec 2026"
    for bad in [("custom", "", "2026-12-10", "2026-12-01"), ("custom", "", "2025-01-01", "2026-12-01"),
                ("monthly", "2026-13", "", ""), ("yearly", "", "", "")]:
        with pytest.raises(rb.BuilderError):
            rb.period(bad[0], bad[1], bad[2], bad[3])


# ------------------------------------------------------------------ filling
def test_summary_fills_kpis_age_and_categories(data, app):
    s = _section(app, "summary", group_key="severity", category_key="category")
    k = {x["key"]: x for x in s["content"]["kpis"]}
    assert k["open"]["value"]["value"] == "4"     # 1, 3, 5, 7 open at end of Nov
    assert k["new"]["value"]["value"] == "3"      # 3, 4, 5
    assert k["closed"]["value"]["value"] == "1"   # 2 closed; 4 is Resolved (not counted as closed)
    assert k["new"]["prev"]["value"] == "2"       # 2 and 7 in Oct
    assert k["open"]["sub"]["value"] == "at end of month"
    age = s["content"]["tables"]["age"]
    assert [h["value"] for h in age["head"]] == ["Severity", "0–14", "15–30", ">30", "Total"]
    p1 = next(r for r in age["rows"] if r["cells"][0]["value"] == "P1")
    assert [c["value"] for c in p1["cells"][1:]] == ["", "1", "2", "3"]   # #3 is 28 days old, #1 and #7 >30
    assert rb.totals_row(age) == ["Grand total", "1", "1", "2", "4"]
    top = s["content"]["tables"]["top_new"]
    assert {r["cells"][0]["value"] for r in top["rows"]} == {"Application", "Database"}
    assert top["rows"][0]["cells"][2]["value"] == "66.7%"


def test_filter_and_tickets_section(data, app):
    s = _section(app, "tickets", filter_key="severity", filter_value="p1", columns=["title", "created", "status"])
    rows = s["content"]["tables"]["tickets"]["rows"]
    titles = [r["cells"][0]["value"] for r in rows]
    assert any("Ticket 1" in t for t in titles) and any("Ticket 3" in t for t in titles)
    assert not any("Ticket 5" in t for t in titles)            # P2 left out by the filter
    assert not any("Ticket 6" in t for t in titles)            # created after the period
    assert [h["value"] for h in s["content"]["tables"]["tickets"]["head"]] == ["Issue", "Reported", "Status", "Counted as"]
    k = {x["key"]: x for x in s["content"]["kpis"]}
    assert k["resolved"]["value"]["value"] == "1" and k["avg"]["value"]["value"].endswith("days")


def test_chart_counts_three_periods(data, app):
    s = _section(app, "chart", series_key="category", periods=3)
    ch = s["content"]["chart"]
    assert [p["value"] for p in ch["periods"]] == ["Sep 2026", "Oct 2026", "Nov 2026"]
    app_ = next(x for x in ch["series"] if x["name"]["value"] == "Application")
    assert [v["value"] for v in app_["values"]] == ["0", "2", "2"]
    svg = rb.chart_svg(ch)
    assert svg.startswith("<svg") and "Application" in svg and "</svg>" in svg
    for t in ("stacked", "line"):
        assert "<svg" in rb.chart_svg(dict(ch, type=t))
    assert rb.chart_svg(dict(ch, type="table")) == ""


# ------------------------------------------------------------------ editing and refresh
def test_edits_kept_on_refresh(data, app):
    s = _section(app, "summary", group_key="severity", category_key="category")
    form = MultiDict({"title": "Customer tickets", "k0_value": "920", "t_age_r0_c1": "7", "notes": "**Hi**"})
    rb.apply_form(s, form)
    k0 = s["content"]["kpis"][0]
    assert k0["value"] == {"value": "920", "data": "4"}
    age = s["content"]["tables"]["age"]
    assert age["rows"][0]["cells"][-1]["value"] == str(sum(int(c["value"] or 0) for c in age["rows"][0]["cells"][1:-1]))
    assert rb.edited_count(s) >= 2
    with app.app_context():
        db = get_db()
        _rec(db, data["screen"], 8, datetime(2026, 11, 15, tzinfo=UTC))      # new data arrives
        new = rb.fill(db, s, NOV)
    merged = rb.merge(s["content"], new)
    k = {x["key"]: x for x in merged["kpis"]}
    assert k["open"]["value"] == {"value": "920", "data": "5"}   # edit kept, data updated
    assert k["new"]["value"]["value"] == "4"                     # unedited value follows data
    assert merged["tables"]["age"]["rows"][0]["cells"][1]["value"] == "7"


def test_ticket_rows_notes_manual_rows_and_order(data, app):
    s = _section(app, "tickets", columns=["title", "status"])
    t = s["content"]["tables"]["tickets"]
    n = len(t["rows"])
    rb.add_row(s, "tickets")
    assert len(t["rows"]) == n + 1 and t["rows"][-1]["manual"]
    form = MultiDict({"t_tickets_r0_note": "**[4 Nov 2026]** Fix deployed", "t_tickets_r1_hide": "1",
                      "t_tickets_r%d_c0" % n: "Extra row", "t_tickets_order": ",".join(str(i) for i in reversed(range(n + 1)))})
    rb.apply_form(s, form)
    assert t["rows"][0]["cells"][0]["value"] == "Extra row"
    assert t["rows"][-1]["note"].startswith("**[4 Nov")
    with app.app_context():
        merged = rb.merge(s["content"], rb.fill(get_db(), s, NOV))
    rows = merged["tables"]["tickets"]["rows"]
    assert rows[0]["cells"][0]["value"] == "Extra row"                 # manual row and order kept
    assert any(r.get("note", "").startswith("**[4 Nov") for r in rows)
    assert sum(1 for r in rows if r.get("hidden")) == 1
    with app.app_context():
        with pytest.raises(rb.BuilderError):
            rb.add_ticket(get_db(), s, "NOPE-1", NOV)
        rb.add_ticket(get_db(), s, "11-26-IM-006", NOV)
        with pytest.raises(rb.BuilderError):
            rb.add_ticket(get_db(), s, "11-26-im-006", NOV)


def test_chart_edits_and_series(data, app):
    s = _section(app, "chart", series_key="category")
    rb.apply_form(s, MultiDict({"ch_s0_v2": "1234", "ch_type": "line", "ch_values": "1", "ch_p2": "November"}))
    ch = s["content"]["chart"]
    assert ch["type"] == "line" and ch["series"][0]["values"][2]["value"] == "1234" and ch["periods"][2]["value"] == "November"
    rb.add_series(s)
    assert ch["series"][-1]["manual"]
    with app.app_context():
        merged = rb.merge(s["content"], rb.fill(get_db(), s, NOV))
    assert merged["chart"]["type"] == "line" and merged["chart"]["series"][0]["values"][2]["value"] == "1234"
    assert merged["chart"]["series"][-1]["manual"]


# ------------------------------------------------------------------ markdown
def test_markdown_is_safe_and_formats():
    h = rb.md_html("**bold** *it* _it2_ ++u++ ==hl== [x](https://a.example/b)\n- one\n- two\n\n1. first\n<script>alert(1)</script>")
    assert "<strong>bold</strong>" in h and "<em>it</em>" in h and "<em>it2</em>" in h and "<u>u</u>" in h
    assert "<mark>hl</mark>" in h and '<a href="https://a.example/b" rel="noopener">x</a>' in h
    assert "<ul><li>one</li><li>two</li></ul>" in h and "<ol><li>first</li></ol>" in h
    assert "<script>" not in h and "&lt;script&gt;" in h
    assert "javascript" not in rb.md_html("[x](javascript:alert(1))").split("href")[0] or "href" not in rb.md_html("[x](javascript:alert(1))")
    assert rb.md_html("snake_case_name 2*3*4") == "<p>snake_case_name 2*3*4</p>"
    assert rb.md_pdf("**b** *i* ++u++ ==h== a--b") == "**b** __i__ --u-- **h** a–b"


def test_timeline(data, app):
    with app.test_request_context():
        db = get_db()
        rid = db.records.find_one({"number": "11-26-IM-003"})["_id"]
        inside = rb.timeline(db, rid, NOV["start"], NOV["end"])
        assert [x["text"] for x in inside] == ["Fix deployed (DVT-5278)."] and inside[0]["day"] == "04 Nov 2026"
        assert len(rb.timeline(db, rid)) == 2


# ------------------------------------------------------------------ reports, versions, finals
def test_report_lifecycle(data, app):
    with app.test_request_context():
        db = get_db()
        doc = rb.create(db, "monthly", NOV, "editor1")
        assert doc["ref"].startswith("RP-") and doc["version"] == 1 and len(doc["sections"]) == 1
        assert doc["title"] == "Monthly report · Nov 2026"
        doc["sections"][0]["content"]["kpis"][0]["value"]["value"] = "999"
        rb.store(db, doc, "admin", "edit", expect_version=1)
        assert doc["version"] == 2 and set(db.rb_reports.find_one({"_id": doc["_id"]})["editors"]) == {"editor1", "admin"}
        with pytest.raises(rb.BuilderError):
            rb.store(db, doc, "editor1", "stale", expect_version=1)     # someone saved in between
        rb.restore(db, doc, 1, "editor1")
        assert doc["version"] == 3 and doc["sections"][0]["content"]["kpis"][0]["value"]["value"] == "4"
        assert [v["version"] for v in rb.versions(db, doc["_id"])] == [3, 2, 1]
        final = rb.generate(db, doc, "editor1")
        html = final["html"]
        assert "Monthly report · Nov 2026" in html and "Previous month" in html
        assert not re.search(r"source|data from|maintained by", html, re.I)
        assert "#ff5050" not in html and "#c43a3a" not in html and "background:#f4b183" not in html
        assert db.rb_reports.find_one({"_id": doc["_id"]})["finals"][0]["final"] == 1
        from pulse.rb_pdf import build_pdf

        pdf = build_pdf(dict(doc, sections=final["sections"]), "Pulse")
        assert pdf[:5] == b"%PDF-" and len(pdf) > 2000
        copy = rb.duplicate(db, doc, "admin")
        assert copy["ref"] != doc["ref"] and len(copy["sections"]) == 1 and copy["title"].startswith("Copy of")
        assert rb.save_template(db, doc, "admin") == 1
        nxt = rb.create(db, "weekly", rb.period("weekly", "2026-11-18"), "editor1")
        assert nxt["sections"][0]["title"]["value"] == doc["sections"][0]["title"]["value"]
        rb.delete(db, copy)
        assert db.rb_reports.count_documents({"_id": copy["_id"]}) == 0


def test_pdf_all_section_types(data, app):
    with app.test_request_context():
        db = get_db()
        parent = db.menus.find_one({"parent_id": None})
        secs = []
        for t in ("summary", "tickets", "chart", "text"):
            s = rb.new_section(db, t, "Section " + t, rb.default_config(db, t, parent["_id"] if t != "text" else None))
            s["content"] = rb.fill(db, s, NOV)
            s["notes"] = "**Bold** and *italic* and ==mark==\n- a\n- b"
            secs.append(s)
        secs[1]["content"]["tables"]["tickets"]["rows"][0]["note"] = "**[4 Nov 2026]** Fix — deployed"
        doc = rb.create(db, "custom", rb.period("custom", date_from="2026-11-01", date_to="2026-11-30"), "editor1",
                        sections=secs)
        from pulse.rb_pdf import build_pdf

        for ctype in ("grouped", "stacked", "line", "table"):
            doc["sections"][2]["content"]["chart"]["type"] = ctype
            assert build_pdf(doc)[:5] == b"%PDF-"
        html = rb.generate(db, doc, "editor1")["html"]
        assert "<strong>Bold</strong>" in html and "<mark>mark</mark>" in html and "Previous period" in html


# ------------------------------------------------------------------ pages and access
def _allow(app, roles=("editor",)):
    with app.app_context():
        features.save_roles(get_db(), "report_builder", list(roles), "admin")


def test_access_by_role(data, client, app):
    login(client, *EDITOR)
    assert client.get("/tools/reports").status_code == 403
    assert "Report builder" not in client.get("/").get_data(as_text=True)
    _allow(app)
    assert client.get("/tools/reports").status_code == 200
    assert "Report builder" in client.get("/").get_data(as_text=True)
    post(client, "/logout", page="/")
    login(client, "viewer1", "Viewer#2026x")
    assert client.get("/tools/reports").status_code == 403


def test_pages_end_to_end(data, client, app):
    _allow(app)
    login(client, *EDITOR)
    page = client.get("/tools/reports/new").get_data(as_text=True)
    assert "Monthly" in page and "Weekly" in page and "Custom range" in page
    token = csrf_from(page)
    r = client.post("/tools/reports/new", data={"csrf_token": token, "kind": "monthly", "month": "2026-11",
                                               "start": "template"})
    assert r.status_code == 302
    url = r.headers["Location"]
    overview = client.get(url).get_data(as_text=True)
    assert "Incident Management" in overview and "Draft history" in overview and "Generate report" in overview
    with app.app_context():
        doc = get_db().rb_reports.find_one({})
    sid = doc["sections"][0]["id"]
    sec_url = "/tools/reports/%s/s/%s" % (doc["_id"], sid)
    html = client.get(sec_url).get_data(as_text=True)
    assert 'name="k0_value"' in html and "Open tickets by age" in html and "Refresh from data" in html
    # add a tickets section and a chart section
    for t in ("tickets", "chart"):
        r = client.post("/tools/reports/%s/sections/add" % doc["_id"],
                        data={"csrf_token": token, "version": str(doc["version"]), "type": t,
                              "parent_id": str(data["parent"]["_id"]), "title": "T " + t})
        assert r.status_code == 302
        doc = get_doc(app, doc["_id"])
    tsec = doc["sections"][1]
    html = client.get("/tools/reports/%s/s/%s" % (doc["_id"], tsec["id"])).get_data(as_text=True)
    assert "Fetch from follow-up timeline" in html and "t_tickets_r0_note" in html
    rid = tsec["content"]["tables"]["tickets"]["rows"][0]["record_id"]
    tl = client.get("/tools/reports/%s/timeline/%s?all=1" % (doc["_id"], rid)).get_json()
    assert "items" in tl and tl["period"] == "Nov 2026"
    # save an edit with a note
    r = client.post("/tools/reports/%s/s/%s" % (doc["_id"], tsec["id"]),
                    data={"csrf_token": token, "version": str(doc["version"]), "action": "save",
                          "t_tickets_r0_note": "**Done** ==now==", "k0_value": "42"})
    assert r.status_code == 302
    doc = get_doc(app, doc["_id"])
    assert doc["sections"][1]["content"]["kpis"][0]["value"]["value"] == "42"
    # stale version is refused
    r = client.post("/tools/reports/%s/s/%s" % (doc["_id"], tsec["id"]),
                    data={"csrf_token": token, "version": "1", "action": "save", "k0_value": "1"}, follow_redirects=True)
    assert "Someone else saved this report" in r.get_data(as_text=True)
    # settings page and refresh
    st = client.get("/tools/reports/%s/s/%s/settings" % (doc["_id"], tsec["id"])).get_data(as_text=True)
    assert "Only tickets where" in st and "Columns" in st
    r = client.post("/tools/reports/%s/s/%s/settings" % (doc["_id"], tsec["id"]),
                    data={"csrf_token": token, "version": str(doc["version"]), "parent_id": str(data["parent"]["_id"]),
                          "f0_key": "severity", "f0_v_severity": "p1", "kpi_open": "1", "columns": ["title", "owner"]})
    assert r.status_code == 302
    doc = get_doc(app, doc["_id"])
    t = doc["sections"][1]["content"]["tables"]["tickets"]
    assert [h["value"] for h in t["head"]] == ["Issue", "Owner"] and len(doc["sections"][1]["content"]["kpis"]) == 1
    assert doc["sections"][1]["content"]["kpis"][0]["value"]["value"] == "42"   # edit kept
    # chart section page shows the svg
    csec = doc["sections"][2]
    assert "<svg" in client.get("/tools/reports/%s/s/%s" % (doc["_id"], csec["id"])).get_data(as_text=True)
    # move, preview, generate, finals, pdf
    client.post("/tools/reports/%s/sections/%s/move" % (doc["_id"], csec["id"]),
                data={"csrf_token": token, "version": str(doc["version"]), "dir": "up"})
    doc = get_doc(app, doc["_id"])
    assert doc["sections"][1]["id"] == csec["id"]
    prev = client.get("/tools/reports/%s/preview" % doc["_id"]).get_data(as_text=True)
    assert "Draft v" in prev
    r = client.post("/tools/reports/%s/generate" % doc["_id"], data={"csrf_token": token, "version": "0"})
    assert get_doc(app, doc["_id"])["finals"] == []          # not confirmed
    client.post("/tools/reports/%s/generate" % doc["_id"], data={"csrf_token": token, "confirm": "1"})
    doc = get_doc(app, doc["_id"])
    assert doc["finals"][0]["final"] == 1
    final = client.get("/tools/reports/%s/final/1" % doc["_id"]).get_data(as_text=True)
    assert "<strong>Done</strong>" in final and "Draft v" not in final
    pdf = client.get("/tools/reports/%s/final/1/pdf" % doc["_id"])
    assert pdf.status_code == 200 and pdf.data[:5] == b"%PDF-"
    dl = client.get("/tools/reports/%s/final/1/download" % doc["_id"])
    assert "attachment" in dl.headers["Content-Disposition"]
    lst = client.get("/tools/reports").get_data(as_text=True)
    assert doc["ref"] in lst and "Final 1" in lst
    # versions page and restore
    assert client.get("/tools/reports/%s/versions/1" % doc["_id"]).status_code == 200
    r = client.post("/tools/reports/%s/versions/1/restore" % doc["_id"], data={"csrf_token": token})
    assert get_doc(app, doc["_id"])["version"] == doc["version"] + 1
    # viewers with the Reports feature can read finals
    post(client, "/logout", page="/")
    login(client, "viewer1", "Viewer#2026x")
    assert client.get("/tools/reports/%s/final/1" % doc["_id"]).status_code == 403
    with app.app_context():
        features.save_roles(get_db(), "reports", ["viewer"], "admin")
    assert client.get("/tools/reports/%s/final/1" % doc["_id"]).status_code == 200
    reports = client.get("/reports").get_data(as_text=True)
    assert doc["title"] in reports


def test_delete_only_by_creator_or_super_admin(data, client, app):
    _allow(app)
    with app.app_context():
        doc = rb.create(get_db(), "monthly", NOV, "someone_else", sections=[])
    login(client, *EDITOR)
    token = csrf_from(client.get("/tools/reports").get_data(as_text=True))
    assert client.post("/tools/reports/%s/delete" % doc["_id"], data={"csrf_token": token}).status_code == 403
    post(client, "/logout", page="/")
    change_admin_password(client)
    token = csrf_from(client.get("/tools/reports").get_data(as_text=True))
    assert client.post("/tools/reports/%s/delete" % doc["_id"], data={"csrf_token": token}).status_code == 302
    with app.app_context():
        assert get_db().rb_reports.count_documents({}) == 0


def get_doc(app, rid):
    with app.app_context():
        return get_db().rb_reports.find_one({"_id": rid})
