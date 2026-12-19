"""Report builder section types added for incident availability, tickets tally, status grids
(HSM health) and count tiles (release summary), plus multi-value / "is not" filters."""
from datetime import datetime, timezone

import pytest

from werkzeug.datastructures import MultiDict

from pulse import report_builder as rb
from pulse.db import get_db

from .conftest import change_admin_password, csrf_from
from .test_records import EDITOR
from .test_report_builder import NOV, _allow, _rec, data, get_doc  # noqa: F401  (fixture)

UTC = timezone.utc


def _incident(db, screen, n, start, minutes, severity="p1", impact="yes", created=None):
    rid = _rec(db, screen, n, created or datetime(start.year, start.month, start.day, tzinfo=UTC), severity=severity)
    data_ = {"data.detected_at": start, "data.customer_impact": impact}
    if minutes is not None:
        data_["data.resolved_at"] = datetime.fromtimestamp(start.timestamp() + minutes * 60)
    db.records.update_one({"_id": rid}, {"$set": data_})
    return rid


def _sec(app, type_, **cfg):
    with app.app_context():
        db = get_db()
        parent = db.menus.find_one({"parent_id": None})
        c = rb.default_config(db, type_, parent["_id"])
        c.update(cfg)
        s = rb.new_section(db, type_, type_.title(), c)
        s["content"] = rb.fill(db, s, NOV)
        return s


def _incidents(app, data):
    with app.app_context():
        db = get_db()
        s = data["screen"]
        # stored like the form stores datetimes: naive, local (GST) time
        _incident(db, s, 21, datetime(2026, 11, 3, 10, 0), 65, severity="p1")
        _incident(db, s, 22, datetime(2026, 11, 9, 23, 0), 201, severity="p2")
        _incident(db, s, 23, datetime(2026, 11, 30, 23, 30), None, severity="p2")      # still open: no duration
        _incident(db, s, 24, datetime(2026, 10, 30, 8, 0), 30, severity="p1")          # previous month
        _incident(db, s, 25, datetime(2026, 12, 1, 0, 30), 30, severity="p1")          # next month (local)


def test_incident_config_detects_fields(data, app):
    s = _sec(app, "incidents")
    cfg = s["config"]
    assert cfg["start_key"] == "detected_at" and cfg["end_key"] == "resolved_at"
    assert cfg["columns"][-1] == "duration" and "detected_at" in cfg["columns"]
    assert cfg["kpis"] == ["avail_all", "avail", "downtime"]


def test_incidents_availability_downtime_and_impact(data, app):
    _incidents(app, data)
    s = _sec(app, "incidents", group_key="severity")
    t = s["content"]["tables"]["incidents"]
    assert t["kind"] == "list" and t["notes"] is False
    assert len(t["rows"]) == 3                                  # 21, 22, 23 started in Nov (GST)
    dur = [r["cells"][-1]["value"] for r in t["rows"]]
    assert dur == ["65", "201", ""]
    assert t["head"][-1]["value"] == "Duration (min)"
    k = {x["key"]: x for x in s["content"]["kpis"]}
    minutes = 30 * 24 * 60
    assert k["downtime"]["value"]["value"] == "266" and k["downtime"]["prev"]["value"] == "30"
    assert k["avail"]["value"]["value"] == "%.2f%%" % (100 - 266 * 100.0 / minutes)
    assert k["avail_all"]["value"]["value"] == k["avail"]["value"]["value"]   # no filter: the same
    imp = s["content"]["tables"]["impact"]
    assert [r["cells"][0]["value"] for r in imp["rows"]] == ["P2", "P1"]
    assert imp["rows"][0]["cells"][1]["value"] == "201"
    assert imp["rows"][0]["cells"][2]["value"] == "%.2f%%" % (201 * 100.0 / minutes)   # 0.47%


def test_incident_filter_not_and_overall(data, app):
    _incidents(app, data)
    s = _sec(app, "incidents", filters=[{"key": "severity", "op": "not", "values": ["p1"]}],
             kpis=["avail_all", "avail", "downtime", "count"])
    k = {x["key"]: x for x in s["content"]["kpis"]}
    assert k["downtime"]["value"]["value"] == "201" and k["count"]["value"]["value"] == "2"
    assert k["avail_all"]["value"]["value"] != k["avail"]["value"]["value"]
    assert k["avail_all"]["sub"]["value"].startswith("all ")
    assert "Severity is not P1" in k["avail"]["sub"]["value"]


def test_duration_field_wins_over_end_minus_start(data, app):
    with app.app_context():
        db = get_db()
        rid = _incident(db, data["screen"], 31, datetime(2026, 11, 5, 9, 0), 10)
        db.records.update_one({"_id": rid}, {"$set": {"data.mins": 45}})
        ts = rb.TicketSet(db, {"parent_id": str(data["parent"]["_id"]), "start_key": "detected_at",
                               "end_key": "resolved_at", "duration_key": "mins"})
        assert rb.duration_min(ts, db.records.find_one({"_id": rid})) == 45
        ts.cfg["duration_key"] = ""
        assert rb.duration_min(ts, db.records.find_one({"_id": rid})) == 10


def test_multi_value_filters(data, app):
    s = _sec(app, "tickets", filters=[{"key": "severity", "op": "is", "values": ["p1", "p2"]},
                                      {"key": "category", "op": "not", "values": ["network"]}],
             columns=["title"])
    titles = " ".join(r["cells"][0]["value"] for r in s["content"]["tables"]["tickets"]["rows"])
    assert "Ticket 5" in titles and "Ticket 3" in titles and "Ticket 1 " not in titles + " "
    with app.app_context():
        ts = rb.TicketSet(get_db(), s["config"])
        assert ts.filter_text == "Severity is P1 or P2 · Category is not Network"
    # older sections with one filter still work
    old = _sec(app, "tickets", filter_key="severity", filter_value="p2", columns=["title"])
    assert [r["cells"][0]["value"].split(" · ")[-1] for r in old["content"]["tables"]["tickets"]["rows"]] == ["Ticket 5"]


def test_count_tiles(data, app):
    s = _sec(app, "tickets", count_key="severity", count_basis="new", kpis=[])
    k = {x["key"]: x for x in s["content"]["kpis"]}
    assert k["cnt:p1"]["value"]["value"] == "02" and k["cnt:p2"]["value"]["value"] == "01"   # 3, 4 / 5
    assert k["cnt:p1"]["prev"]["value"] == "02" and k["cnt:p1"]["label"]["value"] == "P1"
    assert k["cnt:p1"]["sub"]["value"] == "created this month"
    # edits on a tile survive a refresh
    rb.apply_form(s, MultiDict({"k0_value": "05"}))
    with app.app_context():
        merged = rb.merge(s["content"], rb.fill(get_db(), s, NOV))
    assert merged["kpis"][0]["value"] == {"value": "05", "data": "02"}


def test_tally_counts_and_totals(data, app):
    with app.app_context():
        db = get_db()
        pid = str(data["parent"]["_id"])
        s = rb.new_section(db, "tally", "Tickets tally", rb.default_config(db, "tally", pid))
        assert s["config"]["sources"][0] == {"parent_id": pid, "field_key": "severity"}
        s["config"]["sources"] = [{"parent_id": pid, "field_key": "severity"}, {"parent_id": pid, "field_key": ""}]
        s["content"] = rb.fill(db, s, NOV)
    t = s["content"]["tables"]["tally"]
    assert [h["value"] for h in t["head"]] == ["Severity", "Incident Management", "Incident Management", "Grand total"]
    rows = {r["cells"][0]["value"]: [c["value"] for c in r["cells"][1:]] for r in t["rows"]}
    assert rows["P1"] == ["2", "", "2"] and rows["P2"] == ["1", "", "1"] and rows["All"] == ["", "3", "3"]
    assert rb.totals_row(t) == ["Grand total", "3", "3", "6"]
    rb.apply_form(s, MultiDict({"t_tally_r0_c1": "9"}))
    assert t["rows"][0]["cells"][-1]["value"] == "9"           # row total follows the edit


def test_grid_rows_statuses_and_carry_over(data, app):
    s = _sec(app, "grid")
    t = s["content"]["tables"]["grid"]
    assert [h["value"] for h in t["head"]][:3] == ["Server Category", "Server", "IP"]
    assert [h["value"] for h in t["head"]][3:] == ["01 Nov", "02–08 Nov", "09–15 Nov", "16–22 Nov", "23–29 Nov", "30 Nov"]
    assert rb.grid_columns(rb.period("weekly", "2026-12-10"))[0] == "Mon 07 Dec"
    rb.add_row(s, "grid")
    rb.add_row(s, "grid")
    rb.apply_form(s, MultiDict({"t_grid_r0_c0": "Application", "t_grid_r0_c1": "HSM-1", "t_grid_r0_c2": "10.0.0.1",
                                "t_grid_r0_c5": "Warning", "t_grid_r1_c1": "HSM-2"}))
    assert [r["cells"] for r in s["config"]["grid_rows"]][0] == ["Application", "HSM-1", "10.0.0.1"]
    assert t["rows"][0]["cells"][5] == {"value": "Warning", "data": "OK"}
    assert t["rows"][0]["cells"][1] == {"value": "HSM-1", "data": "HSM-1"}   # names are not "edited"
    assert rb.state_colour(t, "Warning") == rb.STATE_COLOURS[1] and rb.state_colour(t, "odd") == "#8592a6"
    with app.app_context():
        merged = rb.merge(s["content"], rb.fill(get_db(), s, NOV))
    assert merged["tables"]["grid"]["rows"][0]["cells"][5]["value"] == "Warning"
    # the next report (a new section from the same config) starts with the rows, statuses at default
    with app.app_context():
        nxt = rb.new_section(get_db(), "grid", "HSM", dict(s["config"]))
        nxt["content"] = rb.fill(get_db(), nxt, rb.period("monthly", "2026-12"))
    rows = nxt["content"]["tables"]["grid"]["rows"]
    assert [r["cells"][1]["value"] for r in rows] == ["HSM-1", "HSM-2"] and rows[0]["cells"][5]["value"] == "OK"
    rb.remove_row(s, "grid", t["rows"][1]["id"])
    assert len(s["config"]["grid_rows"]) == 1


def test_final_html_and_pdf_for_new_types(data, app):
    _incidents(app, data)
    with app.test_request_context():
        db = get_db()
        pid = data["parent"]["_id"]
        secs = []
        for t in ("incidents", "tally", "grid", "tickets"):
            s = rb.new_section(db, t, "Section " + t, rb.default_config(db, t, pid))
            if t == "tickets":
                s["config"].update(count_key="severity")
            s["content"] = rb.fill(db, s, NOV)
            secs.append(s)
        doc = rb.create(db, "monthly", NOV, "editor1", sections=secs)
        rb.add_row(doc["sections"][2], "grid")
        rb.apply_form(doc["sections"][2], MultiDict({"t_grid_r0_c1": "HSM-1", "t_grid_r0_c4": "Down"}))
        from pulse.rb_pdf import build_pdf

        assert build_pdf(doc)[:5] == b"%PDF-"
        html = rb.render_html(doc)
    assert "Duration (min)" in html and "Impact %" in html and "Grand total" in html
    assert "HSM-1" in html and "Down" in html and "Overall availability" in html
    assert "background:#c62828" in html                       # the dot, not the cell
    assert 'td style="background' not in html and "Notes</th>" in html   # only the tickets list has notes


def test_pages_for_new_types(data, client, app):
    """Super Admins add the new section types to the layout and set them up there."""
    change_admin_password(client)
    token = csrf_from(client.get("/tools/reports/layout").get_data(as_text=True))
    with app.app_context():
        lay = rb.get_layout(get_db())
        get_db().rb_reports.update_one({"_id": lay["_id"]}, {"$set": {"sections": []}})
    doc = get_doc(app, lay["_id"])
    pid = str(data["parent"]["_id"])
    for t in ("incidents", "tally", "grid"):
        doc = get_doc(app, doc["_id"])
        r = client.post("/tools/reports/%s/sections/add" % doc["_id"],
                        data={"csrf_token": token, "version": str(doc["version"]), "type": t,
                              "parent_id": pid if t == "incidents" else ""})
        assert r.status_code == 302, t
    doc = get_doc(app, doc["_id"])
    inc, tally, grid = doc["sections"]
    assert grid["title"]["value"] == "Health status" and tally["title"]["value"] == "Tickets tally"
    for s in doc["sections"]:
        page = client.get("/tools/reports/%s/s/%s" % (doc["_id"], s["id"])).get_data(as_text=True)
        assert "Save draft" in page
        st = client.get("/tools/reports/%s/s/%s/settings" % (doc["_id"], s["id"])).get_data(as_text=True)
        assert "Save settings and refill" in st
    # incidents settings: start/end fields, a "not" filter, count tiles
    r = client.post("/tools/reports/%s/s/%s/settings" % (doc["_id"], inc["id"]),
                    data={"csrf_token": token, "version": str(doc["version"]), "parent_id": pid,
                          "start_key": "detected_at", "end_key": "resolved_at", "group_key": "severity",
                          "f0_key": "severity", "f0_op_severity": "not", "f0_v_severity": ["p2", "zz"],
                          "kpi_avail": "1", "kpi_downtime": "1", "count_key": "category", "show_impact": "1",
                          "columns": ["number", "title", "duration"]})
    assert r.status_code == 302
    doc = get_doc(app, doc["_id"])
    cfg = doc["sections"][0]["config"]
    assert cfg["filters"] == [{"key": "severity", "op": "not", "values": ["p2"]}]
    assert cfg["kpis"] == ["avail", "downtime"] and cfg["columns"] == ["number", "title", "duration"]
    assert any(k["key"].startswith("cnt:") for k in doc["sections"][0]["content"]["kpis"])
    # tally settings
    r = client.post("/tools/reports/%s/s/%s/settings" % (doc["_id"], tally["id"]),
                    data={"csrf_token": token, "version": str(doc["version"]), "src0_parent": pid,
                          "src0_field_%s" % pid: "category", "tally_basis": "open"})
    doc = get_doc(app, doc["_id"])
    assert doc["sections"][1]["config"]["sources"] == [{"parent_id": pid, "field_key": "category"}]
    assert doc["sections"][1]["config"]["tally_basis"] == "open"
    # grid: settings, add a row, set a status
    client.post("/tools/reports/%s/s/%s/settings" % (doc["_id"], grid["id"]),
                data={"csrf_token": token, "version": str(doc["version"]), "grid_cols": "Server, IP",
                      "grid_states": "Up, Degraded, Down", "grid_by": "week"})
    doc = get_doc(app, doc["_id"])
    url = "/tools/reports/%s/s/%s" % (doc["_id"], grid["id"])
    client.post(url, data={"csrf_token": token, "rev": str(doc["sections"][2]["rev"]), "action": "addrow:grid"})
    doc = get_doc(app, doc["_id"])
    client.post(url, data={"csrf_token": token, "rev": str(doc["sections"][2]["rev"]), "action": "save",
                           "t_grid_r0_c0": "HSM-A", "t_grid_r0_c3": "Degraded"})
    doc = get_doc(app, doc["_id"])
    g = doc["sections"][2]
    assert g["config"]["grid_rows"][0]["cells"] == ["HSM-A", ""]
    assert g["content"]["tables"]["grid"]["rows"][0]["cells"][3]["value"] == "Degraded"
    page = client.get(url).get_data(as_text=True)
    assert "rb-dot" in page and "<option selected>Degraded</option>" in page
    # incidents: add a ticket by number
    doc = get_doc(app, doc["_id"])
    r = client.post("/tools/reports/%s/s/%s" % (doc["_id"], inc["id"]),
                    data={"csrf_token": token, "rev": str(doc["sections"][0]["rev"]), "action": "addticket:incidents",
                          "ticket_number": "11-26-IM-006"})
    doc = get_doc(app, doc["_id"])
    assert any(r_.get("number") == "11-26-IM-006" for r_ in doc["sections"][0]["content"]["tables"]["incidents"]["rows"])


def test_every_ticket_section_lists_the_tickets_behind_its_kpis(data, app):
    for type_ in ("summary", "tickets", "chart"):
        s = _sec(app, type_, kpis=["open", "new", "closed", "resolved"])
        t = s["content"]["tables"]["tickets"]
        assert t["kind"] == "list" and t["notes"] is True, type_
        k = {x["key"]: int(x["value"]["value"]) for x in s["content"]["kpis"]}
        counted = [r["cells"][-1]["value"] for r in t["rows"]]
        for key, word in (("open", "Open"), ("new", "New"), ("closed", "Closed"), ("resolved", "Resolved")):
            assert sum(1 for c in counted if word in c.split(" · ")) == k[key], (type_, key)
        assert t["total"] == len(t["rows"])
        assert "Ticket 6" not in " ".join(r["cells"][0]["value"] for r in t["rows"])   # December, in no card
    # only the cards chosen decide the rows
    s = _sec(app, "summary", kpis=["new"])
    rows = s["content"]["tables"]["tickets"]["rows"]
    assert len(rows) == int(s["content"]["kpis"][0]["value"]["value"]) == 3
    assert {r["cells"][-1]["value"] for r in rows} == {"New"}
    # the table can be turned off for summary and chart sections, and the column dropped
    assert "tickets" not in _sec(app, "summary", show_list=False)["content"]["tables"]
    s = _sec(app, "chart", counted_col=False, columns=["title"])
    assert [h["value"] for h in s["content"]["tables"]["tickets"]["head"]] == ["Issue"]


def test_ticket_list_notes_kept_on_refresh_in_summary(data, app):
    s = _sec(app, "summary")
    t = s["content"]["tables"]["tickets"]
    rb.apply_form(s, MultiDict({"t_tickets_r0_note": "**Escalated** to the entity"}))
    with app.app_context():
        merged = rb.merge(s["content"], rb.fill(get_db(), s, NOV))
    assert merged["tables"]["tickets"]["rows"][0]["note"] == "**Escalated** to the entity"
    assert t["rows"][0]["id"] == merged["tables"]["tickets"]["rows"][0]["id"]


def test_column_field_mapping_refills_the_column(data, app):
    _incidents(app, data)
    s = _sec(app, "incidents", group_key="severity")
    t = s["content"]["tables"]["incidents"]
    j = t["keys"].index("title")
    with app.app_context():
        db = get_db()
        choices = dict(rb.column_choices(db, s))
        assert "duration" in choices and "severity" in choices
        n = rb.remap_columns(db, s, MultiDict({"t_incidents_k%d" % j: "severity"}), NOV)
    assert n == 1 and t["keys"][j] == "severity" and t["head"][j]["value"] == "Severity"
    assert {r["cells"][j]["value"] for r in t["rows"]} == {"P1", "P2"}
    assert s["config"]["columns"][j] == "severity"
    with app.app_context():       # refresh keeps the new column
        merged = rb.merge(s["content"], rb.fill(get_db(), s, NOV))
    assert merged["tables"]["incidents"]["keys"][j] == "severity"
    # ticket lists: "counted as" can be picked back after it was dropped
    tk = _sec(app, "tickets", counted_col=False, columns=["title", "status"])
    with app.app_context():
        rb.remap_columns(get_db(), tk, MultiDict({"t_tickets_k1": "counted"}), NOV)
    assert tk["config"]["counted_col"] is True and tk["config"]["columns"] == ["title"]
    assert any("Open" in r["cells"][1]["value"] for r in tk["content"]["tables"]["tickets"]["rows"])


def test_time_and_duration_edits_recalculate(data, app):
    import copy

    _incidents(app, data)
    s = _sec(app, "incidents", group_key="severity", kpis=["avail_all", "avail", "downtime", "count"],
             columns=["number", "severity", "detected_at", "resolved_at", "duration"])
    t = s["content"]["tables"]["incidents"]
    minutes = 30 * 24 * 60
    before = copy.deepcopy(s["content"])
    # row 0: 65 min -> end moved one hour later = 125 min; row 1 (P2, 201) hidden
    end0 = t["rows"][0]["cells"][3]["value"]
    assert end0 == "03 Nov 2026, 11:05 AM"
    rb.apply_form(s, MultiDict({"t_incidents_r0_c3": "03 Nov 2026, 12:05 PM", "t_incidents_r1_hide": "1"}))
    assert rb.recalc(s, NOV, before)
    assert t["rows"][0]["cells"][4]["value"] == "125"
    k = {x["key"]: x for x in s["content"]["kpis"]}
    assert k["downtime"]["value"]["value"] == "125" and k["count"]["value"]["value"] == "2"
    assert k["avail"]["value"]["value"] == "%.2f%%" % (100 - 125 * 100.0 / minutes)
    assert k["avail_all"]["value"]["value"] == "%.2f%%" % (100 - 125 * 100.0 / minutes)   # 266 + (125 - 266)
    imp = {r["cells"][0]["value"]: r["cells"][1]["value"] for r in s["content"]["tables"]["impact"]["rows"]}
    assert imp == {"P1": "125", "P2": "0"}
    # a duration typed by hand is used as is
    before = copy.deepcopy(s["content"])
    rb.apply_form(s, MultiDict({"t_incidents_r0_c4": "30", "t_incidents_r1_hide": "1"}))
    rb.recalc(s, NOV, before)
    assert {x["key"]: x for x in s["content"]["kpis"]}["downtime"]["value"]["value"] == "30"
    # KPI typed by hand with no time change is left alone
    before = copy.deepcopy(s["content"])
    rb.apply_form(s, MultiDict({"k2_value": "999", "t_incidents_r1_hide": "1"}))
    assert not rb.recalc(s, NOV, before)
    assert rb.parse_when("2026-11-03 10:00") and rb.parse_when("03 Nov 2026") and not rb.parse_when("soon")


def test_section_view_and_no_page_numbers(data, client, app):
    from .conftest import login
    from .test_records import EDITOR

    _allow(app)
    login(client, *EDITOR)
    with app.app_context():
        doc = rb.create(get_db(), "monthly", NOV, "editor1", sections=rb.layout_sections(get_db()))
    whole = client.get("/tools/reports/%s/view" % doc["_id"]).get_data(as_text=True)
    one = client.get("/tools/reports/%s/view?sid=%s" % (doc["_id"], doc["sections"][3]["id"])).get_data(as_text=True)
    assert whole.count('<section class="pg') == len(doc["sections"])
    assert one.count('<section class="pg') == 1 and doc["sections"][3]["title"]["value"] in one
    assert "page 1 of" not in whole.lower() and "page 1 of" not in one.lower()


def test_column_choices_all_fields_a_to_z_and_add_remove(data, app):
    _incidents(app, data)
    s = _sec(app, "incidents", columns=["number", "duration"])
    with app.app_context():
        db = get_db()
        ch = rb.column_choices(db, s)
        labels = [l for _, l in ch]
        assert labels == sorted(labels, key=str.lower)
        d = dict(ch)
        assert d["field:title"] == "Title" and "title" not in d   # the Title field is offered, not "Ticket no. · title"
        assert "Impact Summary" in labels and "Root Cause" in labels and "RCA Document" not in labels
        rb.add_column(db, s, "incidents", "field:title", NOV)
        t = s["content"]["tables"]["incidents"]
        assert t["keys"] == ["number", "duration", "field:title"] and t["head"][-1]["value"] == "Title"
        assert t["rows"][0]["cells"][-1]["value"].startswith("Ticket ")
        assert s["config"]["columns"] == ["number", "duration", "field:title"]
        merged = rb.merge(s["content"], rb.fill(db, s, NOV))
        assert merged["tables"]["incidents"]["keys"][-1] == "field:title"
        rb.remove_column(s, "incidents", 0)
        assert t["keys"] == ["duration", "field:title"] and len(t["rows"][0]["cells"]) == 2
        with pytest.raises(rb.BuilderError):
            rb.add_column(db, s, "incidents", "nope", NOV)


def test_find_tickets_by_query_and_add_them(data, client, app):
    from .conftest import login
    from .test_records import EDITOR

    _allow(app)
    with app.test_request_context():
        db = get_db()
        doc = rb.create(db, "monthly", NOV, "editor1", sections=rb.layout_sections(db))
        i = next(n for n, x in enumerate(doc["sections"]) if "tickets" in (x["content"].get("tables") or {}))
        s = doc["sections"][i]
        # the query: date defaults to the report period, conditions combine
        q, spec = rb.find_query(db, s, MultiDict({"c0_key": "severity", "c0_v_severity": ["p1", "p2"],
                                                  "c1_key": "category", "c1_op_category": "not",
                                                  "c1_v_category": "network", "cols": ["severity", "nope"]}), NOV)
        assert spec["from"].isoformat() == "2026-11-01" and spec["to"].isoformat() == "2026-11-30"
        assert spec["cols"] == ["severity"] and len(spec["conditions"]) == 2
        rows, total = rb.find_tickets(db, s, q, spec["cols"])
        assert total == 3 and [r["number"] for r in rows] == ["11-26-IM-003", "11-26-IM-004", "11-26-IM-005"]
        q2, _ = rb.find_query(db, s, MultiDict({"c0_key": "severity", "c0_v_severity": "p2"}), NOV)
        assert rb.find_tickets(db, s, q2, [])[1] == 1
        q3, _ = rb.find_query(db, s, MultiDict({"from": "2026-09-01", "to": "2026-12-31", "date_key": "created"}), NOV)
        assert rb.find_tickets(db, s, q3, [])[1] == 7
        with pytest.raises(rb.BuilderError):
            rb.find_query(db, s, MultiDict({"from": "2026-11-30", "to": "2026-11-01"}), NOV)
        old = db.records.find_one({"number": "11-26-IM-006"})
    login(client, *EDITOR)
    url = "/tools/reports/%s/s/%s/find/tickets" % (doc["_id"], s["id"])
    page = client.get(url + "?run=1&c0_key=severity&c0_v_severity=p2&cols=severity").get_data(as_text=True)
    assert "1 ticket found" in page and "11-26-IM-005" in page and "in the table" in page
    token = csrf_from(page)
    r = client.post(url, data={"csrf_token": token, "rev": "0", "pick": [str(old["_id"])]})
    assert r.status_code == 302
    doc = get_doc(app, doc["_id"])
    rows = doc["sections"][i]["content"]["tables"]["tickets"]["rows"]
    added = [x for x in rows if x.get("number") == "11-26-IM-006"]
    assert added and added[0]["manual"] and len(added[0]["cells"]) == len(doc["sections"][i]["content"]["tables"]["tickets"]["keys"])
    with app.app_context():      # kept on refresh even though December is outside the period
        merged = rb.merge(doc["sections"][i]["content"], rb.fill(get_db(), doc["sections"][i], NOV))
    assert any(x.get("number") == "11-26-IM-006" for x in merged["tables"]["tickets"]["rows"])
    sec = client.get("/tools/reports/%s/s/%s" % (doc["_id"], s["id"])).get_data(as_text=True)
    assert "Find tickets" in sec and "ticket_number" not in sec
