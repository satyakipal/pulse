"""Tools > Bulk update: role access, filters, status/owner change, history, audit, notification."""
from pulse.db import get_db

from .conftest import change_admin_password, login, post
from .test_records import EDITOR, _create


def _parent(app):
    with app.app_context():
        return str(get_db().menus.find_one({"name": "Incident Management"})["_id"])


def _make(client, n=3):
    login(client, *EDITOR)
    for i in range(n):
        _create(client, title="Ticket %d" % i)


def test_access_is_role_based(seeded, client, app):
    _make(client, 1)
    assert client.get("/tools/update").status_code == 403
    assert "Bulk update" not in client.get("/").get_data(as_text=True)
    admin = app.test_client()
    change_admin_password(admin)
    assert admin.get("/tools/update").status_code == 200
    post(admin, "/admin/users/tool-access", {"bulk_update__roles": ["editor", "viewer"]}, page="/admin/users")
    with app.app_context():
        from pulse import features
        assert features.allowed_roles(get_db(), "bulk_update") == ["editor"]
    assert client.get("/tools/update").status_code == 200
    assert "Bulk update" in client.get("/").get_data(as_text=True)


def test_list_filters_and_update(seeded, client, app):
    _make(client, 3)
    admin = app.test_client()
    change_admin_password(admin)
    pid = _parent(app)
    page = "/tools/update?type=%s&range=7d" % pid
    html = admin.get(page).get_data(as_text=True)
    assert html.count('name="ids"') == 3 and "Set status: Closed" in html and "Update selected" in html
    assert admin.get(page + "&user=nobody").get_data(as_text=True).count('name="ids"') == 0
    assert admin.get(page + "&user=editor1").get_data(as_text=True).count('name="ids"') == 3
    with app.app_context():
        recs = list(get_db().records.find().sort("created_at", 1))
    ids = [str(r["_id"]) for r in recs[:2]]
    r = post(admin, page, {"ids": ids, "new_status": "closed", "new_owner": "admin"}, page=page)
    assert r.status_code == 302 and "/tools/update/" in r.headers["Location"]
    with app.app_context():
        db = get_db()
        done = [db.records.find_one({"_id": rr["_id"]}) for rr in recs]
        assert [d["data"]["status"] for d in done] == ["closed", "closed", "open"]
        assert [d["owner"] for d in done[:2]] == ["admin", "admin"] and done[2]["owner"] == "editor1"
        assert done[0]["sgroup"] == "closed" and done[0]["closed_at"]
        assert done[0]["history"][-1]["fields"] == ["owner"]
        per_ticket = list(db.audit.find({"action": "updated"}))
        assert len(per_ticket) == 2 and {c["label"] for c in per_ticket[0]["changes"]} == {"Status", "Owner"}
        summary = db.audit.find_one({"action": "bulk_updated"})
        assert summary["number"].startswith("UP-") and "2 updated" in summary["changes"][-1]["new"]
        run = db.bulk_updates.find_one()
        notes = list(db.notifications.find({"audit_id": summary["_id"]}))
        assert notes and not db.notifications.find_one({"audit_id": per_ticket[0]["_id"]})
    out = admin.get(r.headers["Location"]).get_data(as_text=True)
    assert run["ref"] in out and recs[0]["number"] in out
    opened = admin.get("/notifications/open/%s" % run["_id"])
    assert "/tools/update/%s" % run["_id"] in opened.headers["Location"]
    # Filter on current status
    assert admin.get(page + "&status=closed").get_data(as_text=True).count('name="ids"') == 2


def test_update_needs_a_change_and_tickets(seeded, client, app):
    _make(client, 1)
    admin = app.test_client()
    change_admin_password(admin)
    page = "/tools/update?type=%s&range=7d" % _parent(app)
    with app.app_context():
        rid = str(get_db().records.find_one()["_id"])
    def say(data, url=page):
        return post(admin, url, data, page=page).get_data(as_text=True)

    assert "Choose a new status" in say({"ids": [rid]})
    assert "Tick at least one ticket" in say({"new_status": "closed"})
    assert "listed statuses" in say({"ids": [rid], "new_status": "bogus"})
    assert "listed users" in say({"ids": [rid], "new_owner": "ghost"})
    # A ticket outside the filters can't be smuggled in
    assert "Tick at least one ticket" in say({"ids": [rid], "new_status": "closed"}, page + "&user=nobody")
    with app.app_context():
        assert get_db().records.find_one()["data"]["status"] == "open"
    # Custom range over a year is refused
    html = admin.get(page.replace("range=7d", "range=custom&from=2024-01-01&to=2026-01-05")).get_data(as_text=True)
    assert "at most 1 year" in html
