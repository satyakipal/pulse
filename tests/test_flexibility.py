"""Nothing is tied to a particular screen, menu or field name.

A brand-new ticket type is built in Portal Management with field names no code knows about
("Stage", "Urgency", "Owner Team", "External Ref", "Opened On", "Fixed On"), given roles on the
field form, and then used through every tool. Afterwards fields and options are renamed and a
field is added; every tool keeps working and offers the new field.
"""
from datetime import datetime, timezone

from pulse import features, roles
from pulse import report_builder as rb
from pulse import ticket_reports as tr
from pulse.audit import record_refs, record_title
from pulse.db import get_db
from pulse.indexing import status_field
from pulse.menus import MenuRepository
from pulse.screens import ScreenRepository, clean_options

from .conftest import change_admin_password, post

UTC = timezone.utc


def _opts(labels, groups=None):
    return clean_options(labels, [], ["1"] * len(labels), [], groups or [])


def _build(app):
    with app.app_context():
        db = get_db()
        sr, mr = ScreenRepository(db), MenuRepository(db)
        s = sr.create("Vendor escalation", "Escalation")
        tab = s["tabs"][0]["id"]
        add = lambda **v: sr.save_field(sr.get(s["_id"]), dict(tab_id=tab, **v))  # noqa: E731
        add(label="Summary line", key="summary_line", control="text", role="title", show_in_list="1")
        add(label="Stage", key="stage", control="dropdown", role="status",
            options=_opts(["Raised", "With vendor", "Fixed", "Dropped"], ["open", "progress", "closed", "cancelled"]))
        add(label="Urgency", key="urgency", control="radio", role="priority", options=_opts(["U1", "U2"]))
        add(label="Owner Team", key="owner_team", control="dropdown", role="entity",
            options=_opts(["Payments", "Identity"]))
        add(label="External Ref", key="ext_ref", control="text", role="ref_id")
        add(label="Opened On", key="opened_on", control="datetime", role="start")
        add(label="Fixed On", key="fixed_on", control="datetime", role="end")
        parent = mr.create("Vendor Escalations", "🧯", "Escalations raised with vendors", acronym="VE")
        mr.create("Raise escalation", "➕", parent_id=parent["_id"], view="create", screen_id=s["_id"])
        ledger = mr.create("All escalations", "📋", parent_id=parent["_id"], view="list", screen_id=s["_id"])
        mr.set_ledger(mr.get(parent["_id"]), ledger["_id"])
        for k in ("bulk_update", "report_builder", "ticket_reports", "reports"):
            features.save_roles(db, k, ["editor"], "admin")
        return str(s["_id"]), str(parent["_id"])


def test_new_ticket_type_works_with_every_tool(app, client):
    sid, pid = _build(app)
    change_admin_password(client)

    # create two tickets through the real form
    for title, stage, ref in (("Card token refresh fails", "raised", "VND-77"), ("OTP delay", "fixed", "VND-78")):
        r = post(client, "/m/raise-escalation", {"summary_line": title, "stage": stage, "urgency": "u1",
                                                 "owner_team": "payments", "ext_ref": ref},
                 page="/m/raise-escalation", content_type="multipart/form-data")
        assert r.status_code == 302, r.get_data(as_text=True)[:400]

    with app.app_context():
        db = get_db()
        s = ScreenRepository(db).get(sid)
        recs = list(db.records.find({"screen_id": s["_id"]}).sort("number", 1))
        assert [r["number"][-6:] for r in recs] == ["VE-001", "VE-002"]
        assert status_field(s)["key"] == "stage"
        assert [r["sgroup"] for r in recs] == ["open", "closed"]          # "Fixed" counts as closed
        assert record_title(s, recs[0]) == "Card token refresh fails"
        assert record_refs(s, recs[0])["ref_id"] == "VND-77"
        assert tr.find_ticket(db, pid, "vnd-77")["_id"] == recs[0]["_id"]  # Ref ID search
        assert roles.field(s, "priority")["key"] == "urgency"
        assert roles.field(s, "entity")["key"] == "owner_team"
        cfg = rb.default_config(db, "incidents", pid)
        assert (cfg["group_key"], cfg["start_key"], cfg["end_key"]) == ("owner_team", "opened_on", "fixed_on")
        assert pid in [str(t["_id"]) for t in tr.ticket_types(db)]

    # every page that lists ticket types or tickets opens and shows the new type
    with app.app_context():
        rid = str(get_db().records.find_one({"data.ext_ref": "VND-77"})["_id"])
    rec_url = "/s/vendor-escalation/r/%s" % rid
    pages = ["/", "/?range=month", "/m/all-escalations", "/m/all-escalations?q=token", "/m/raise-escalation",
             "/my", "/search?q=VND-77", "/search?q=token", rec_url, rec_url + "/report.pdf",
             "/m/all-escalations/export.xlsx", "/tools/update", "/tools/update?parent_id=%s" % pid,
             "/tools/reports", "/tools/ticket-reports", "/tools/bulk/new", "/dashboard/entity-tickets",
             "/dashboard/sp-onboarding", "/admin/screens/%s" % sid, "/audit", "/notifications"]
    for url in pages:
        r = client.get(url)
        assert r.status_code == 200, url
        if url in ("/m/all-escalations", "/search?q=VND-77"):
            assert "Card token refresh fails" in r.get_data(as_text=True), url
    assert "Vendor Escalations" in client.get("/tools/ticket-reports").get_data(as_text=True)
    assert "Payments" in client.get("/dashboard/entity-tickets").get_data(as_text=True)   # entity by role
    with app.app_context():
        from pulse import scheduled_reports as sched
        db = get_db()
        d = sched.track_data(db, db.menus.find_one({"_id": __import__("bson").ObjectId(pid)}),
                             datetime(2020, 1, 1, tzinfo=UTC), datetime(2100, 1, 1, tzinfo=UTC))
        assert d["active"] and d["sf"]["key"] == "stage" and d["pf"]["key"] == "urgency"

    # ticket report on the new type: field list = every field of the screen
    r = post(client, "/tools/ticket-reports/new", {"parent_id": pid, "ticket": "VND-77"}, page="/tools/ticket-reports")
    assert r.status_code == 302
    with app.app_context():
        rep = get_db().ticket_reports.find_one({})
    post(client, "/tools/ticket-reports/%s" % rep["_id"], {"action": "add", "name": "Summary", "title": "Summary"},
         page="/tools/ticket-reports/%s" % rep["_id"])
    with app.app_context():
        sec = get_db().ticket_reports.find_one({})["sections"][0]
    page = "/tools/ticket-reports/%s/s/%s" % (rep["_id"], sec["id"])
    html = client.get(page).get_data(as_text=True)
    for label in ("Stage", "Urgency", "Owner Team", "External Ref"):
        assert label in html

    # rename fields and options, add a field: nothing breaks, the new field is offered
    with app.app_context():
        db = get_db()
        sr = ScreenRepository(db)
        s = sr.get(sid)
        stage = next(f for f in s["fields"] if f["key"] == "stage")
        opts = [dict(o, label={"Fixed": "Done & dusted"}.get(o["label"], o["label"])) for o in stage["options"]]
        sr.save_field(s, dict(stage, label="Progress", options=opts), stage["id"])
        team = next(f for f in sr.get(sid)["fields"] if f["key"] == "owner_team")
        sr.save_field(sr.get(sid), dict(team, label="Handled by"), team["id"])
        sr.save_field(sr.get(sid), {"tab_id": s["tabs"][0]["id"], "label": "Vendor contact", "control": "text"})
        s = sr.get(sid)
        assert status_field(s)["key"] == "stage"                       # still the status, renamed
        assert roles.field(s, "entity")["key"] == "owner_team"
        from pulse.indexing import status_group
        assert status_group("Done & dusted", status_field(s)) == "closed"
        assert "Vendor contact" in [l for _, l in tr.field_choices(tr.ticket_screen(db, db.records.find_one({}), pid))]
        assert "vendor_contact" in [f["key"] for f in rb.column_fields(s)]
    html = client.get(page).get_data(as_text=True)
    assert "Vendor contact" in html and "Progress" in html and "Handled by" in html
    assert "Done &amp; dusted" in client.get("/m/all-escalations").get_data(as_text=True)
    for url in pages:
        assert client.get(url).status_code == 200, url


def test_field_form_sets_role_and_status_groups(app, client, seeded):
    change_admin_password(client)
    sid = str(seeded["_id"])
    sev = next(f for f in seeded["fields"] if f["key"] == "severity")
    html = client.get("/admin/screens/%s/fields/%s" % (sid, sev["id"])).get_data(as_text=True)
    assert "What this field means to the tools" in html and "Priority / severity" in html
    # a wrong role for the field type is refused
    with app.app_context():
        sr = ScreenRepository(get_db())
        s = sr.get(sid)
        import pytest
        from pulse.screens import SchemaError
        with pytest.raises(SchemaError):
            sr.save_field(s, dict(sev, role="start"), sev["id"])
        # only one field per role on a screen
        st = next(f for f in s["fields"] if f["key"] == "status")
        sr.save_field(s, dict(st, role="status"), st["id"])
        sr.save_field(sr.get(sid), dict(sev, role="status"), sev["id"])
        s = sr.get(sid)
        assert [f["key"] for f in s["fields"] if f.get("role") == "status"] == ["severity"]
        assert status_field(s)["key"] == "severity"


def test_sync_regroups_records_when_counts_as_changes(app, seeded):
    with app.app_context():
        db = get_db()
        sr = ScreenRepository(db)
        s = sr.get(seeded["_id"])
        st = next(f for f in s["fields"] if f["key"] == "status")
        db.records.insert_one({"screen_id": s["_id"], "number": "x", "data": {"status": st["options"][0]["value"]},
                               "sgroup": "open", "created_at": datetime.now(UTC)})
        opts = [dict(o, group="closed") if i == 0 else o for i, o in enumerate(st["options"])]
        sr.save_field(s, dict(st, options=opts), st["id"])
        from pulse.indexing import sync_status_groups
        sync_status_groups(db, sr.get(s["_id"]))
        assert db.records.find_one({"number": "x"})["sgroup"] == "closed"
