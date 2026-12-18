"""Load test: fill a SEPARATE database with fake tickets and time the main pages.

It copies your menus and screens (read only) from the live database into a test database,
creates fake users and tickets that use your real dropdown values, then opens the dashboards,
ledgers, searches and exports and prints how long each took. Your real data is never changed:
the script refuses to write to the database named in config.yaml.

    cd /opt/pulse
    PULSE_CONFIG=/etc/pulse/config.yaml .venv/bin/python scripts/load_test.py --records 1000000
    # later runs, timings only:
    PULSE_CONFIG=/etc/pulse/config.yaml .venv/bin/python scripts/load_test.py --skip-generate
    # remove the test database when done:
    PULSE_CONFIG=/etc/pulse/config.yaml .venv/bin/python scripts/load_test.py --drop

1,000,000 tickets take roughly 15-40 minutes to generate and 3-6 GB of disk in MongoDB.
"""
import argparse
import os
import random
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pymongo import MongoClient  # noqa: E402

from pulse.config import load_config  # noqa: E402

# Share of tickets per parent menu acronym (Adhoc and Planned Activities are left out).
SPLIT = {"CUS": 50, "INC": 15, "PRB": 15, "COM": 10, "RM": 3, "SPO": 2}
EDITORS = 7
PASSWORD = "LoadTest#2026x"
WORDS = ("token mismatch timeout gateway issuer wallet sharing document visa failover latency "
         "certificate expired login otp profile update download consent signature queue backlog "
         "redis network dns firewall database lock api error retry slow stuck duplicate").split()


def now_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def copy_structure(src, dst):
    for name in ("menus", "screens"):
        dst[name].delete_many({})
        docs = list(src[name].find())
        if docs:
            dst[name].insert_many(docs)
    return list(dst.menus.find()), {s["_id"]: s for s in dst.screens.find()}


def make_users(db):
    from pulse.users import UserRepository

    repo = UserRepository(db)
    db.users.delete_many({})
    repo.create("lt_admin", PASSWORD, "super_admin", display_name="Load Test Admin")
    names = []
    for i in range(1, EDITORS + 1):
        u = "lt_editor%d" % i
        repo.create(u, PASSWORD, "editor", display_name="Editor %d" % i)
        names.append(u)
    db.users.update_many({}, {"$set": {"must_change_password": False}})
    return names


def fake_value(field, created, rnd, editors, n):
    from pulse.indexing import ID_RX

    c = field["control"]
    opts = [o["value"] for o in field.get("options", []) if o.get("active", True)]
    if c in ("dropdown", "radio"):
        return rnd.choice(opts) if opts else None
    if c in ("multidropdown", "multiselect"):
        return rnd.sample(opts, min(len(opts), rnd.choice((1, 1, 2)))) if opts else []
    if c == "checkbox":
        return rnd.random() < 0.5
    if c == "user":
        return rnd.choice(editors)
    if c in ("date", "datetime"):
        return created + timedelta(days=rnd.randint(-2, 20), hours=rnd.randint(0, 23))
    if c == "text":
        if field.get("data_type") in ("integer", "decimal"):
            return rnd.randint(1, 5000)
        if ID_RX.search("%s %s" % (field["label"], field["key"].replace("_", " "))):
            return "%s-%d" % (rnd.choice(("JIRA", "SNOW", "DWP", "INC")), 100000 + n)
        return " ".join(rnd.choice(WORDS) for _ in range(rnd.randint(2, 5))).capitalize()
    if c in ("textarea", "markdown"):
        return " ".join(rnd.choice(WORDS) for _ in range(rnd.randint(8, 30))).capitalize() + "."
    return None


def generate(db, menus, screens, editors, total, years, seed=7):
    from pulse.indexing import derived, status_field, status_group
    from pulse.records import apply_calculated
    from pulse.screens import ScreenRepository

    rnd = random.Random(seed)
    parents = {m["_id"]: m for m in menus if m.get("parent_id") is None}
    tracks = []
    for m in menus:
        p = parents.get(m.get("parent_id"))
        if p and m.get("view") == "create" and m.get("screen_id") in screens and (p.get("acronym") or "") in SPLIT:
            tracks.append((p["acronym"], m, screens[m["screen_id"]]))
    if not tracks:
        sys.exit("No create sub menus for %s found in the copied menus." % ", ".join(SPLIT))
    weights = [SPLIT[a] for a, _, _ in tracks]
    for name in ("records", "audit", "attachments", "counters", "notifications", "exports"):
        db[name].delete_many({})
    end = now_utc()
    start = end - timedelta(days=365 * years)
    span = (end - start).total_seconds()
    counters = {}
    fields = {sid: [f for f in ScreenRepository.fields(s)] for sid, s in screens.items()}
    status = {sid: status_field(s) for sid, s in screens.items()}
    batch, audit, files = [], [], []
    t0 = time.time()
    # created times in order, so numbering follows the calendar
    stamps = sorted(start + timedelta(seconds=rnd.random() * span) for _ in range(total))
    for n, created in enumerate(stamps):
        acr, menu, screen = rnd.choices(tracks, weights)[0]
        sid = screen["_id"]
        month = created.strftime("%m-%y")
        counters[(acr, month)] = counters.get((acr, month), 0) + 1
        number = "%s-%s-%03d" % (month, acr, counters[(acr, month)])
        data = {}
        for f in fields[sid]:
            if f["control"] in ("file", "table", "auto_number", "calculated"):
                continue
            v = fake_value(f, created, rnd, editors, n)
            if v not in (None, "", []):
                data[f["key"]] = v
        sf = status[sid]
        if sf and sf.get("options"):
            closed = [o["value"] for o in sf["options"] if status_group(o["label"]) == "closed"]
            other = [o["value"] for o in sf["options"] if status_group(o["label"]) != "closed"]
            age = (end - created).days
            p_closed = 0.995 if age > 90 else (0.8 if age > 14 else 0.35)
            pool = closed if (closed and rnd.random() < p_closed) or not other else other
            data[sf["key"]] = rnd.choice(pool)
        file_fields = [f for f in fields[sid] if f["control"] == "file"]
        if file_fields:
            f = rnd.choice(file_fields)
            metas = [{"original_name": "evidence_%d.pdf" % i, "stored_name": "%s_%d.pdf" % (number, i),
                      "path": "loadtest/none.pdf", "size": rnd.randint(50000, 3000000),
                      "content_type": "application/pdf", "uploaded_by": rnd.choice(editors),
                      "uploaded_at": created} for i in range(rnd.choice((1, 2)))]
            data[f["key"]] = metas if f.get("multiple") else metas[0]
        apply_calculated(screen, data)
        owner = rnd.choice(editors)
        updated = min(end, created + timedelta(days=rnd.randint(0, 30)))
        doc = {"screen_id": sid, "screen_version": screen.get("version", 1), "menu_id": menu["_id"],
               "number": number, "data": data, "created_at": created, "updated_at": updated,
               "created_by": owner, "updated_by": owner, "owner": owner,
               "history": [{"at": created, "by": owner, "action": "created"}], "comments": []}
        doc.update(derived(screen, number, data, None, updated))
        doc.pop("reopened_at", None)
        batch.append(doc)
        if len(batch) >= 5000 or n == total - 1:
            ids = db.records.insert_many(batch, ordered=False).inserted_ids
            for d, _id in zip(batch, ids):
                audit.append({"at": d["created_at"], "action": "created", "username": d["created_by"],
                              "user_name": d["created_by"], "screen_id": d["screen_id"],
                              "record_id": _id, "number": d["number"], "title": "", "changes": []})
                if d["sgroup"] == "closed":
                    audit.append({"at": d["updated_at"], "action": "updated", "username": d["owner"],
                                  "user_name": d["owner"], "screen_id": d["screen_id"], "record_id": _id,
                                  "number": d["number"], "title": "",
                                  "changes": [{"key": "status", "label": "Status", "old": "", "new": "Closed"}]})
                for f in fields[d["screen_id"]]:
                    v = d["data"].get(f["key"]) if f["control"] == "file" else None
                    for m in (v if isinstance(v, list) else [v] if v else []):
                        files.append(dict(m, record_id=_id, screen_id=d["screen_id"], field=f["key"]))
            db.audit.insert_many(audit, ordered=False)
            if files:
                db.attachments.insert_many(files, ordered=False)
            batch, audit, files = [], [], []
            done = n + 1
            rate = done / max(time.time() - t0, 0.001)
            print("  %8d / %d tickets  (%.0f/s, ~%d min left)" % (done, total, rate, (total - done) / rate / 60),
                  flush=True)
    for (acr, month), seq in counters.items():
        mm, yy = month.split("-")
        db.counters.update_one({"screen_id": None, "field": "record_no:" + acr, "period": "20%s-%s" % (yy, mm)},
                               {"$set": {"seq": seq}}, upsert=True)


def timings(cfg_path, db_name, upload_dir):
    from pulse import create_app, dashboard, jobs
    from pulse.db import get_db

    app = create_app(cfg_path, overrides={"mongo": {"db_name": db_name},
                                          "storage": {"upload_path": upload_dir}})
    app.config["WTF_CSRF_ENABLED"] = False
    dashboard.CACHE_SECONDS = 0  # time real work, not the cache
    with app.app_context():
        db = get_db()
        ledgers = [m for m in db.menus.find({"view": "list", "active": {"$ne": False}})]
        sample = db.records.find_one({"sgroup": "closed"}, sort=[("created_at", 1)])
        ref = next((k for k in (sample or {}).get("keys", [])[1:]), None) if sample else None
        print("\nDatabase: %d tickets, %d audit entries, %d attachment entries" % (
            db.records.estimated_document_count(), db.audit.estimated_document_count(),
            db.attachments.estimated_document_count()))
    pages = [("Overview: day (landing page)", "/?p=day"), ("Overview: week", "/?p=week"),
             ("Overview: month", "/?p=month"), ("Overview: year", "/?p=year"),
             ("SP Onboarding: year", "/dashboard/sp-onboarding?p=year"),
             ("Entity tickets: month", "/dashboard/entity-tickets?p=month"),
             ("Entity tickets: year", "/dashboard/entity-tickets?p=year")]
    for m in ledgers[:3]:
        pages += [("Ledger %s: first page" % m["name"], "/m/%s" % m["slug"]),
                  ("Ledger %s: page 200" % m["name"], "/m/%s?page=200" % m["slug"]),
                  ("Ledger %s: text search (6 months)" % m["name"], "/m/%s?q=gateway" % m["slug"]),
                  ("Ledger %s: text search in %d" % (m["name"], datetime.now().year - 3),
                   "/m/%s?q=gateway&period=y%d" % (m["slug"], datetime.now().year - 3))]
    if sample:
        pages += [("Top search: oldest ticket number", "/search?q=%s" % sample["number"])]
    if ref:
        pages += [("Top search: reference ID", "/search?q=%s" % ref)]
    pages += [("Top search: text (6 months)", "/search?q=latency"),
              ("My records", "/my"), ("Audit trail", "/audit"), ("Audit text search", "/audit?q=Closed")]
    if ledgers:
        pages += [("Excel export: 3 months (direct)", "/m/%s/export.xlsx?range=3m" % ledgers[0]["slug"])]
    results = []
    for who in ("lt_admin", "lt_editor1"):
        client = app.test_client()
        client.post("/login", data={"username": who, "password": PASSWORD})
        print("\nAs %s:" % who)
        for label, url in pages:
            t = time.time()
            resp = client.get(url)
            ms = (time.time() - t) * 1000
            results.append((who, label, resp.status_code, ms))
            print("  %-55s %4d  %7.0f ms" % (label, resp.status_code, ms), flush=True)
    if ledgers:
        client = app.test_client()
        client.post("/login", data={"username": "lt_editor1", "password": PASSWORD})
        client.get("/m/%s/export.xlsx?range=1y" % ledgers[0]["slug"])
        t = time.time()
        n = jobs.work(app, once=True)
        print("\nBackground export, last 12 months of %s: %d job(s) in %.1f s" % (
            ledgers[0]["name"], n, time.time() - t))
        with app.app_context():
            job = get_db().exports.find_one(sort=[("created_at", -1)])
            if job:
                print("  status %s, %s rows, %.1f MB" % (job["status"], job.get("rows"), (job.get("size") or 0) / 1048576))
    slow = [r for r in results if r[3] > 2000]
    print("\nPages over 2 seconds: %d of %d" % (len(slow), len(results)))
    for who, label, code, ms in slow:
        print("  %s  %s  %.1f s" % (who, label, ms / 1000))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--records", type=int, default=1000000)
    ap.add_argument("--years", type=int, default=10)
    ap.add_argument("--db", default="pulse_loadtest", help="test database name (default pulse_loadtest)")
    ap.add_argument("--skip-generate", action="store_true", help="reuse the test data, only time pages")
    ap.add_argument("--drop", action="store_true", help="delete the test database and exit")
    args = ap.parse_args()
    cfg_path = os.environ.get("PULSE_CONFIG")
    cfg = load_config(cfg_path)
    if args.db == cfg["mongo"]["db_name"]:
        sys.exit("Refusing: %r is the portal's own database. Use another --db name." % args.db)
    client = MongoClient(cfg["mongo"]["uri"], serverSelectionTimeoutMS=8000)
    if args.drop:
        client.drop_database(args.db)
        print("Dropped %s." % args.db)
        return
    src, dst = client[cfg["mongo"]["db_name"]], client[args.db]
    upload_dir = os.path.join(tempfile.gettempdir(), "pulse_loadtest_uploads")
    if not args.skip_generate:
        print("Copying menus and screens from %s to %s…" % (src.name, dst.name))
        menus, screens = copy_structure(src, dst)
        editors = make_users(dst)
        from pulse.db import ensure_indexes

        ensure_indexes(dst)
        print("Generating %d tickets over %d years…" % (args.records, args.years))
        t = time.time()
        generate(dst, menus, screens, editors, args.records, args.years)
        print("Generated in %.1f min." % ((time.time() - t) / 60))
    timings(cfg_path, args.db, upload_dir)


if __name__ == "__main__":
    main()
