"""Dashboards: Overview (landing page), SP Onboarding, Entity tickets."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from pulse import dashboard
from pulse.db import get_db
from pulse.menus import MenuRepository
from pulse.records import RecordRepository
from pulse.screens import ScreenRepository, clean_options
from pulse.users import UserRepository

from .conftest import change_admin_password, login


def opts(*labels):
    return clean_options(list(labels), [], ["1"] * len(labels))


def _build(app):
    """Two tracks: Problems (with Responsible Entity) and SP Onboarding (with Go Live Date)."""
    with app.app_context():
        db = get_db()
        UserRepository(db).create("ed1", "Editor#2026x", "editor", display_name="Edith One")
        sr, mr = ScreenRepository(db), MenuRepository(db)

        def screen(name, label, fields):
            s = sr.create(name, label)
            for f in fields:
                sr.save_field(sr.get(s["_id"]), dict(f, tab_id=s["tabs"][0]["id"]))
            return sr.get(s["_id"])

        prob = screen("Problem", "Problem", [
            {"label": "Issue Title", "control": "text"},
            {"label": "Responsible Entity", "control": "dropdown", "options": opts("Fednet", "DDA")},
            {"label": "Issue Priority", "control": "dropdown", "options": opts("P1", "P2")},
            {"label": "Status", "control": "dropdown", "options": opts("Created", "Pending", "Closed")},
            {"label": "Closure Date", "control": "datetime", "upcoming": "1"}])
        sp = screen("SP Onboarding", "Provider", [
            {"label": "Service Provider Name", "control": "text"},
            {"label": "Go Live Date", "control": "date"},
            {"label": "Environment", "control": "dropdown", "options": opts("Production", "Sandbox")},
            {"label": "Status", "control": "dropdown", "options": opts("Live in Production", "UAT Complete", "On Hold")}])
        out = {}
        for name, acr, s in (("Problem Management", "PM", prob), ("Service Provider Onboarding", "SPO", sp)):
            p = mr.create(name, "•", acronym=acr)
            mr.create("New " + s["record_label"], "•", parent_id=p["_id"], view="create", screen_id=s["_id"])
            mr.create(s["record_label"] + " List", "•", parent_id=p["_id"], view="list", screen_id=s["_id"])
            out[acr] = p
        rr = RecordRepository(db, app.config["UPLOAD_PATH"])
        who = SimpleNamespace(username="ed1", display_name="Edith One")
        today = datetime.now(timezone(timedelta(hours=4))).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        recs = []
        for ent, st, title in (("fednet", "created", "Token mismatch"), ("fednet", "pending", "Timeout"),
                               ("dda", "closed", "Visa check"), ("dda", "created", "Slow query")):
            recs.append(rr.create(prob, {"issue_title": title, "responsible_entity": ent, "issue_priority": "p1",
                                         "status": st, "closure_date": today + timedelta(days=2, hours=10)}, {}, who, acronym="PM"))
        # the closed one was closed yesterday, per the audit trail
        db.audit.insert_one({"at": datetime.now(timezone.utc) - timedelta(days=1), "action": "updated", "username": "ed1",
                             "user_name": "Edith One", "screen_id": prob["_id"], "record_id": recs[2]["_id"],
                             "changes": [{"key": "status", "label": "Status", "old": "Created", "new": "Closed"}]})
        # an overdue one
        db.records.update_one({"_id": recs[3]["_id"]}, {"$set": {"data.closure_date": today - timedelta(days=3)}})
        for name, gl, st in (("Wallet", 5, "uat_complete"), ("Bank", -30, "live_in_production"), ("Pay", 60, "")):
            rr.create(sp, {"service_provider_name": name, "go_live_date": today + timedelta(days=gl),
                           "environment": "production", "status": st}, {}, who, acronym="SPO")
        return {"prob": prob, "sp": sp, "parents": out}


def test_status_groups():
    g = dashboard.status_group
    assert [g(x) for x in ("Open", "Reopened", "In Progress", "UAT Complete", "Pending For RCA", "On - Hold",
                           "Blocked", "Closed without RCA", "Resolved", "Completed", "Cancelled",
                           "Live in Production", "")] == \
        ["open", "open", "progress", "progress", "pending", "pending", "pending", "closed", "closed",
         "closed", "closed", "closed", "open"]
    assert g("On boarded") == "closed" and g("Onboarding") == "open"


def test_period_defaults_and_custom():
    per = dashboard.period({})
    assert per["kind"] == "day" and per["days"] == 1
    assert dashboard.period({"p": "year"})["days"] == 365
    assert "at most 1 year" in dashboard.period({"p": "custom", "from": "2025-01-01", "to": "2026-06-30"})["error"]
    assert per["prev_end_utc"] == per["start_utc"]
    per = dashboard.period({"p": "custom", "from": "2026-12-01", "to": "2026-12-10"})
    assert per["days"] == 10 and per["label"] == "01–10 Dec 2026" and per["prev_label"] == "21–30 Nov 2026"
    assert dashboard.period({"p": "custom", "from": "x"})["error"]


def test_overview_is_landing_page(app, client):
    _build(app)
    change_admin_password(client)
    html = client.get("/").get_data(as_text=True)
    assert "Who is busy where" in html and "Edith One" in html
    assert "vs start of period" in html and "Upcoming activity" in html
    assert "Closure Date" in html  # upcoming lists the date field it came from
    assert "Issues by responsible entity" in html and "Fednet</span>" in html
    assert 'class="seg-opt on"><input type="radio" name="p" value="day" checked>' in html
    assert client.get("/?p=month").status_code == 200
    assert client.get("/?p=custom&from=2026-12-01&to=2026-12-10").status_code == 200


def test_overview_numbers(app):
    built = _build(app)
    with app.test_request_context("/"):
        user = UserRepository(get_db()).find_by_username("admin")
        d = dashboard.overview(get_db(), user, {})
    k = d["kpi"]
    assert k["open"] == 5  # 3 open problems + UAT and no-status providers (live one is closed)
    assert k["closed"] == 2 and k["created"] == 7  # Visa check and the live provider, closed today
    assert k["overdue"] == 1
    row = next(r for r in d["heat"] if r["user"]["username"] == "ed1")
    assert row["open"] == 5 and row["overdue"] == 1 and row["closed"] == 2
    ents = {r["name"]: r["counts"] for r in d["entities"]}
    assert ents["Fednet"] == [1, 0, 1, 0] and ents["DDA"] == [1, 0, 0, 1]
    # a lookup value added later shows up at once
    with app.app_context():
        sr = ScreenRepository(get_db())
        s = sr.get(built["prob"]["_id"])
        f = next(x for x in s["fields"] if x["key"] == "responsible_entity")
        sr.save_field(s, dict(f, options=f["options"] + opts("GSB")), field_id=f["id"])
    with app.test_request_context("/"):
        d = dashboard.overview(get_db(), UserRepository(get_db()).find_by_username("admin"), {})
    assert "GSB" in [r["name"] for r in d["entities"]]


def test_sp_and_entity_pages(app, client):
    _build(app)
    change_admin_password(client)
    html = client.get("/dashboard/sp-onboarding").get_data(as_text=True)
    assert "Onboarding pipeline" in html and "Wallet" in html and "Go-lives by month" in html
    assert "Bank" not in html.split("Providers not live yet")[1]  # live providers are not listed
    with app.test_request_context("/"):
        d = dashboard.sp_onboarding(get_db(), UserRepository(get_db()).find_by_username("admin"), {})
    assert d["kpi"]["live"] == 1 and d["kpi"]["uat"] == 1 and d["kpi"]["onboarding"] == 1 and d["kpi"]["upcoming"] == 1
    html = client.get("/dashboard/entity-tickets").get_data(as_text=True)
    assert "Tickets by responsible entity and status" in html and "Token mismatch" in html
    assert "Visa check" not in html  # closed: hidden by the default open + pending filter
    html = client.get("/dashboard/entity-tickets?group=closed").get_data(as_text=True)
    assert "Visa check" in html
    html = client.get("/dashboard/entity-tickets?entity=DDA").get_data(as_text=True)
    assert "Slow query" in html and "Token mismatch" not in html


def test_dashboard_respects_menu_access(app, client):
    built = _build(app)
    with app.app_context():
        get_db().users.update_one({"username": "ed1"}, {"$set": {"menu_access": {str(built["parents"]["PM"]["_id"]): "none"}}})
    login(client, "ed1", "Editor#2026x")
    html = client.get("/dashboard/entity-tickets").get_data(as_text=True)
    assert "No entity field found" in html
    html = client.get("/").get_data(as_text=True)
    assert "Token mismatch" not in html
