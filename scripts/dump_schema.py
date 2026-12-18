"""Dump the portal's structure for dashboard design: menus, sub menus, screens, fields, and
record statistics (counts by month, option value counts, fill rates). No free-text values,
files, user names or passwords are included (people picked in user fields show as user1, user2...).

    cd <app dir> && PULSE_CONFIG=config.yaml .venv/bin/python scripts/dump_schema.py > pulse_schema.json
"""
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pymongo import MongoClient  # noqa: E402

from pulse.config import load_config  # noqa: E402

OPTION_CONTROLS = ("dropdown", "radio", "multiselect", "multidropdown")
SAFE_VALUE_CONTROLS = OPTION_CONTROLS + ("checkbox", "user")


def main():
    cfg = load_config()["mongo"]
    db = MongoClient(cfg["uri"], serverSelectionTimeoutMS=8000)[cfg["db_name"]]
    menus = list(db.menus.find())
    screens = {s["_id"]: s for s in db.screens.find()}
    out = {"menus": [], "screens": []}
    for m in sorted((m for m in menus if m.get("parent_id") is None), key=lambda m: m.get("order", 0)):
        subs = [x for x in menus if x.get("parent_id") == m["_id"]]
        out["menus"].append({
            "name": m.get("name"), "emoji": m.get("emoji"), "acronym": m.get("acronym"),
            "description": m.get("description"), "active": m.get("active", True),
            "sub_menus": [{"name": x.get("name"), "emoji": x.get("emoji"), "view": x.get("view"),
                           "description": x.get("description"), "active": x.get("active", True),
                           "screen": screens.get(x.get("screen_id"), {}).get("name")}
                          for x in sorted(subs, key=lambda x: x.get("order", 0))]})
    people = {}
    for s in screens.values():
        recs = list(db.records.find({"screen_id": s["_id"]}))
        live = [r for r in recs if not r.get("deleted")]
        months = Counter(r["created_at"].strftime("%Y-%m") for r in live if r.get("created_at"))
        tabs = {t["id"]: t.get("name") for t in s.get("tabs", [])}
        fields = []
        for f in s.get("fields", []):
            info = {k: f.get(k) for k in ("key", "label", "control", "data_type", "required",
                                          "show_in_list", "searchable", "active", "multiple",
                                          "transpose", "calc", "default")}
            info = {k: v for k, v in info.items() if v not in (None, "", False) or k in ("required", "active")}
            info["tab"] = tabs.get(f.get("tab_id"))
            if f.get("options"):
                info["options"] = [{"value": o.get("value"), "label": o.get("label"),
                                    "active": o.get("active", True)} for o in f["options"]]
            if f.get("columns"):
                info["columns"] = [{"key": c.get("key"), "label": c.get("label"), "control": c.get("control"),
                                    "data_type": c.get("data_type"),
                                    "options": [o.get("label") for o in c.get("options") or []] or None}
                                   for c in f["columns"]]
            values = [r.get("data", {}).get(f["key"]) for r in live]
            filled = [v for v in values if v not in (None, "", [], {})]
            info["filled"] = "%d/%d" % (len(filled), len(live))
            if f.get("control") in SAFE_VALUE_CONTROLS:
                c = Counter()
                for v in filled:
                    for item in (v if isinstance(v, list) else [v]):
                        if f.get("control") == "user":
                            item = people.setdefault(item, "user%d" % (len(people) + 1))
                        c[str(item)] += 1
                info["value_counts"] = dict(c.most_common(30))
            fields.append(info)
        out["screens"].append({
            "name": s.get("name"), "slug": s.get("slug"), "record_label": s.get("record_label"),
            "tabs": [t.get("name") for t in sorted(s.get("tabs", []), key=lambda t: t.get("order", 0))],
            "records": len(live), "deleted": len(recs) - len(live),
            "owners": len({r.get("owner") for r in live}),
            "oldest": min((r["created_at"] for r in live if r.get("created_at")), default=None),
            "newest": max((r["created_at"] for r in live if r.get("created_at")), default=None),
            "created_by_month": dict(sorted(months.items())),
            "fields": fields})
    out["users"] = {r: db.users.count_documents({"active": True, "role": r})
                    for r in ("viewer", "editor", "super_admin")}
    out["audit_entries"] = db.audit.count_documents({})
    json.dump(out, sys.stdout, indent=2, default=str)


if __name__ == "__main__":
    main()
