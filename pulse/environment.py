"""Beta mode: a Super Admin marks this server as a test copy (Portal Management › System › Beta mode).

settings {_id: "environment", beta: bool, label: str, colour: key}. When beta is on, a badge sits
next to the logo (and on the sign-in page), browser tabs start with the label, and the side bar
takes a different colour, so the test server is never mistaken for production.

The setting belongs to the server, not to its data: backups leave it out and a restore never
overwrites it (backup.RUNTIME_SETTINGS), so restoring a beta backup on production keeps
production unmarked.
"""
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Dict

SETTING_ID = "environment"
DEFAULT_LABEL = "BETA"
MAX_LABEL = 12

# key -> (name, swatch shown on the settings page)
COLOURS = OrderedDict([
    ("amber", ("Amber", "#f59e0b")),
    ("teal", ("Teal", "#0d9488")),
    ("rose", ("Rose", "#e11d48")),
    ("slate", ("Slate (dark)", "#334155")),
])
DEFAULT_COLOUR = "amber"


def get(db) -> Dict:
    doc = db.settings.find_one({"_id": SETTING_ID}) or {}
    colour = doc.get("colour") if doc.get("colour") in COLOURS else DEFAULT_COLOUR
    return {"beta": bool(doc.get("beta")), "label": (doc.get("label") or DEFAULT_LABEL)[:MAX_LABEL],
            "colour": colour, "by": doc.get("by"), "at": doc.get("at")}


def save(db, beta, label, colour, by: str) -> Dict:
    label = " ".join((label or "").split())[:MAX_LABEL] or DEFAULT_LABEL
    colour = colour if colour in COLOURS else DEFAULT_COLOUR
    db.settings.update_one({"_id": SETTING_ID},
                           {"$set": {"beta": bool(beta), "label": label, "colour": colour, "by": by,
                                     "at": datetime.now(timezone.utc)}}, upsert=True)
    return get(db)
