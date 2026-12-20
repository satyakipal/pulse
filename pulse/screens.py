"""Screen definitions: tabs and fields configured by Super Admins.

A screen document:
{
  name, slug, record_label, description,
  tabs: [{id, name, order}],
  fields: [{id, key, label, tab_id, order, control, data_type, max_char, default,
            required, placeholder, help, width, show_in_list, searchable, active,
            options: [{value, label, active}], prefix, accept}],
}
Field keys never change once created, so stored records keep their meaning.
Removing a field archives it (active=false); its stored values stay.
"""
import re
from typing import Dict, List, Optional, Tuple

from pymongo import ASCENDING

from .util import new_id, oid, slugify, utcnow

# Input controls offered in the builder, with the data types each one allows.
CONTROLS = {
    "text": ("Text input", ("string", "integer", "decimal")),
    "textarea": ("Multi-line text", ("string",)),
    "markdown": ("Rich text (Markdown)", ("string",)),
    "dropdown": ("Single-select dropdown", ("string",)),
    "radio": ("Radio buttons", ("string",)),
    "multiselect": ("Multi-select (checkboxes)", ("list",)),
    "multidropdown": ("Multi-select dropdown", ("list",)),
    "user": ("User (people in the portal)", ("user",)),
    "checkbox": ("Checkbox (yes / no)", ("boolean",)),
    "date": ("Date", ("date",)),
    "datetime": ("Date and time", ("datetime",)),
    "file": ("File upload", ("file",)),
    "auto_number": ("Record number (MM-YY-ACRONYM-001, monthly)", ("string",)),
    "table": ("Table (rows and columns)", ("table",)),
    "calculated": ("Calculated (from two fields)", ("decimal",)),
}
CALC_OPS = {"+": "Add (+)", "-": "Subtract (−)", "*": "Multiply (×)", "/": "Divide (÷)"}
CALC_UNITS = {"minutes": "Minutes", "hours": "Hours", "days": "Days"}


def calc_operands(screen: dict, exclude_key: str = "") -> List[dict]:
    """Fields a calculated field can use: numbers, other calculated fields, dates."""
    return [f for f in screen.get("fields", []) if f.get("active", True) and f["key"] != exclude_key
            and ((f["control"] == "text" and f["data_type"] in ("integer", "decimal"))
                 or f["control"] in ("calculated", "date", "datetime"))]
DATA_TYPES = {
    "string": "String", "integer": "Integer", "decimal": "Decimal", "boolean": "Boolean",
    "date": "Date", "datetime": "Date / timestamp", "file": "File",
    "list": "List of options", "table": "Table rows", "user": "User",
}
OPTION_CONTROLS = ("dropdown", "radio", "multiselect", "multidropdown")
MULTI_CONTROLS = ("multiselect", "multidropdown")
# Column types for table fields: key -> (label, control, data_type). Every single-field
# type except file upload and record number, which don't fit inside a table row.
COLUMN_TYPES = {
    "text": ("Text", "text", "string"),
    "integer": ("Whole number", "text", "integer"),
    "decimal": ("Decimal number", "text", "decimal"),
    "textarea": ("Multi-line text", "textarea", "string"),
    "markdown": ("Rich text (Markdown)", "markdown", "string"),
    "dropdown": ("Single-select dropdown", "dropdown", "string"),
    "radio": ("Radio buttons", "radio", "string"),
    "multiselect": ("Multi-select (checkboxes)", "multiselect", "list"),
    "multidropdown": ("Multi-select dropdown", "multidropdown", "list"),
    "user": ("User", "user", "user"),
    "checkbox": ("Checkbox (yes / no)", "checkbox", "boolean"),
    "date": ("Date", "date", "date"),
    "datetime": ("Date and time", "datetime", "datetime"),
}
MAX_COLUMNS = 20

# What a field MEANS, chosen by the Super Admin on the field form. Tools find "the status field",
# "the priority field" … by this role, so renaming a field (or its options) never breaks them.
# Fields with no role fall back to a guess from the label. One field per role per screen.
_OPT = ("dropdown", "radio")
_DATES = ("date", "datetime")
FIELD_ROLES = {
    "status": ("Status", _OPT),
    "priority": ("Priority / severity", _OPT),
    "entity": ("Responsible / assigned entity", OPTION_CONTROLS),
    "category": ("Category", OPTION_CONTROLS),
    "title": ("Ticket title", ("text",)),
    "ref_id": ("Ref ID (searchable identifier)", ("text",)),
    "ref_type": ("Ref type", ("text", "dropdown", "radio")),
    "name": ("Name (e.g. service provider name)", ("text", "dropdown", "radio")),
    "start": ("Start time (incident start / detected)", _DATES),
    "end": ("End time (resolved / restored)", _DATES),
    "duration": ("Duration / downtime", ("calculated", "text")),
    "go_live": ("Go-live date", _DATES),
}
# Status options: which group each option counts in. "" = guess from the option's label.
STATUS_GROUPS = {"open": "Open", "progress": "In progress", "pending": "Pending / on hold",
                 "closed": "Closed", "cancelled": "Cancelled (closed, hidden from lists)"}


def role_field(screen: Optional[dict], role: str) -> Optional[dict]:
    """The active field the Super Admin gave this role on the screen, if any."""
    if not screen:
        return None
    for f in screen.get("fields", []):
        if f.get("role") == role and f.get("active", True):
            return f
    return None
WIDTHS = {"third": "One third", "half": "Half", "two_thirds": "Two thirds", "full": "Full row"}
DEFAULT_WIDTH = {"calculated": "third", "textarea": "full", "markdown": "full", "file": "half", "table": "full",
                 "multiselect": "half", "multidropdown": "third"}

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
RESERVED_KEYS = {"_id", "id", "number", "created_at", "updated_at", "created_by", "updated_by"}
MAX_LABEL = 80


class SchemaError(ValueError):
    pass


def default_max_char(control: str) -> Optional[int]:
    return {"text": 255, "textarea": 4000, "markdown": 20000}.get(control)


class ScreenRepository:
    def __init__(self, db):
        self.db = db
        self.col = db.screens

    @staticmethod
    def ensure_indexes(db) -> None:
        db.screens.create_index([("slug", ASCENDING)], unique=True, name="uniq_slug")

    # ---- screens ----
    def all(self) -> List[dict]:
        return list(self.col.find().sort("name", ASCENDING))

    def get(self, screen_id) -> Optional[dict]:
        _id = oid(screen_id)
        return self.col.find_one({"_id": _id}) if _id else None

    def by_slug(self, slug: str) -> Optional[dict]:
        return self.col.find_one({"slug": slug})

    def create(self, name: str, record_label: str, description: str = "", user: str = "") -> dict:
        name, record_label = (name or "").strip(), (record_label or "").strip()
        if not name:
            raise SchemaError("Screen name is required.")
        if not record_label:
            raise SchemaError("Record label is required, e.g. Incident.")
        base = slugify(name)
        slug, n = base, 2
        while self.col.find_one({"slug": slug}):
            slug, n = "%s-%d" % (base, n), n + 1
        now = utcnow()
        doc = {
            "name": name, "slug": slug, "record_label": record_label,
            "description": (description or "").strip(),
            "tabs": [{"id": new_id(), "name": "General Information", "order": 1}],
            "fields": [], "version": 1,
            "created_at": now, "updated_at": now, "created_by": user, "updated_by": user,
        }
        doc["_id"] = self.col.insert_one(doc).inserted_id
        return doc

    def update_meta(self, screen: dict, name: str, record_label: str, description: str,
                    user: str = "") -> None:
        if not (name or "").strip() or not (record_label or "").strip():
            raise SchemaError("Screen name and record label are required.")
        self._save(screen, {"name": name.strip(), "record_label": record_label.strip(),
                            "description": (description or "").strip()}, user)

    def _save(self, screen: dict, changes: dict, user: str) -> None:
        changes.update(updated_at=utcnow(), updated_by=user)
        self.col.update_one({"_id": screen["_id"]}, {"$set": changes, "$inc": {"version": 1}})
        screen.update(changes)

    # ---- tabs ----
    @staticmethod
    def tabs(screen: dict) -> List[dict]:
        return sorted(screen.get("tabs", []), key=lambda t: t["order"])

    @staticmethod
    def tab(screen: dict, tab_id: str) -> Optional[dict]:
        return next((t for t in screen.get("tabs", []) if t["id"] == tab_id), None)

    def add_tab(self, screen: dict, name: str, user: str = "") -> dict:
        name = (name or "").strip()
        if not name:
            raise SchemaError("Tab name is required.")
        tabs = self.tabs(screen)
        tab = {"id": new_id(), "name": name[:MAX_LABEL], "order": len(tabs) + 1}
        self._save(screen, {"tabs": tabs + [tab]}, user)
        return tab

    def rename_tab(self, screen: dict, tab_id: str, name: str, user: str = "") -> None:
        name = (name or "").strip()
        if not name:
            raise SchemaError("Tab name is required.")
        tabs = self.tabs(screen)
        for t in tabs:
            if t["id"] == tab_id:
                t["name"] = name[:MAX_LABEL]
        self._save(screen, {"tabs": tabs}, user)

    def move_tab(self, screen: dict, tab_id: str, direction: int, user: str = "") -> None:
        tabs = self.tabs(screen)
        self._save(screen, {"tabs": _swap(tabs, tab_id, direction)}, user)

    def delete_tab(self, screen: dict, tab_id: str, user: str = "") -> None:
        if any(f["tab_id"] == tab_id and f.get("active", True) for f in screen["fields"]):
            raise SchemaError("Move or remove this tab's fields first.")
        tabs = [t for t in self.tabs(screen) if t["id"] != tab_id]
        if not tabs:
            raise SchemaError("A screen needs at least one tab.")
        for i, t in enumerate(tabs, start=1):
            t["order"] = i
        # Archived fields on the deleted tab move to the first tab.
        fields = screen["fields"]
        for f in fields:
            if f["tab_id"] == tab_id:
                f["tab_id"] = tabs[0]["id"]
        self._save(screen, {"tabs": tabs, "fields": fields}, user)

    # ---- fields ----
    @staticmethod
    def fields(screen: dict, tab_id: Optional[str] = None, include_archived: bool = False) -> List[dict]:
        out = [f for f in screen.get("fields", [])
               if (include_archived or f.get("active", True))
               and (tab_id is None or f["tab_id"] == tab_id)]
        if tab_id is None:
            tab_order = {t["id"]: t["order"] for t in screen.get("tabs", [])}
            return sorted(out, key=lambda f: (tab_order.get(f["tab_id"], 99), f["order"]))
        return sorted(out, key=lambda f: f["order"])

    @staticmethod
    def field(screen: dict, field_id: str) -> Optional[dict]:
        return next((f for f in screen.get("fields", []) if f["id"] == field_id), None)

    def list_columns(self, screen: dict) -> List[dict]:
        return [f for f in self.fields(screen) if f.get("show_in_list")]

    def save_field(self, screen: dict, values: dict, field_id: Optional[str] = None,
                   user: str = "") -> dict:
        """Create a field, or update the one with field_id. Raises SchemaError."""
        existing = self.field(screen, field_id) if field_id else None
        if field_id and existing is None:
            raise SchemaError("Field not found.")
        field = clean_field(values, screen, existing)
        fields = [f for f in screen["fields"] if not existing or f["id"] != existing["id"]]
        if existing is None:
            field["id"] = new_id()
            field["active"] = True
            field["order"] = 1 + max([f["order"] for f in fields if f["tab_id"] == field["tab_id"]],
                                     default=0)
        else:
            field["id"] = existing["id"]
            field["active"] = existing.get("active", True)
            if existing["tab_id"] != field["tab_id"]:
                field["order"] = 1 + max([f["order"] for f in fields
                                          if f["tab_id"] == field["tab_id"]], default=0)
            else:
                field["order"] = existing["order"]
        if field.get("role"):
            for f in fields:
                if f.get("role") == field["role"]:
                    f["role"] = ""
        fields.append(field)
        self._save(screen, {"fields": fields}, user)
        return field

    DEFAULT_EMAIL_SUBJECT = "{number} · {title}"

    @staticmethod
    def email_settings(screen: dict) -> dict:
        e = screen.get("email") or {}
        return {"subject": e.get("subject") or ScreenRepository.DEFAULT_EMAIL_SUBJECT}

    def set_email_template(self, screen: dict, keys: List[str], subject: str, user: str = "") -> None:
        """Fields listed in the "Email ticket" message (ticked keys, form order) and its subject."""
        keys = set(keys)
        fields = screen["fields"]
        for f in fields:
            f["in_email"] = f["key"] in keys
        subject = (subject or "").strip()[:200] or self.DEFAULT_EMAIL_SUBJECT
        self._save(screen, {"fields": fields, "email": {"subject": subject}}, user)

    @staticmethod
    def email_fields(screen: dict) -> List[dict]:
        return [f for f in ScreenRepository.fields(screen) if f.get("in_email")]

    def purge_field(self, screen: dict, field_id: str, user: str = "") -> dict:
        """Delete a removed (archived) field for good, with its values in every record.
        Returns the deleted field. Active fields must be removed first."""
        field = self.field(screen, field_id)
        if not field:
            raise SchemaError("Field not found.")
        if field.get("active", True):
            raise SchemaError("Remove the field first; only removed fields can be deleted permanently.")
        self._save(screen, {"fields": [f for f in screen["fields"] if f["id"] != field_id]}, user)
        self.db.records.update_many({"screen_id": screen["_id"]},
                                    {"$unset": {"data.%s" % field["key"]: ""}})
        return field

    def move_field(self, screen: dict, field_id: str, direction: int, user: str = "") -> None:
        field = self.field(screen, field_id)
        if not field:
            raise SchemaError("Field not found.")
        same_tab = self.fields(screen, field["tab_id"], include_archived=True)
        reordered = _swap(same_tab, field_id, direction)
        orders = {f["id"]: f["order"] for f in reordered}
        fields = screen["fields"]
        for f in fields:
            if f["id"] in orders:
                f["order"] = orders[f["id"]]
        self._save(screen, {"fields": fields}, user)

    def set_field_flag(self, screen: dict, field_id: str, flag: str, value: bool,
                       user: str = "") -> None:
        if flag not in ("active", "required", "show_in_list", "searchable", "fit", "locked", "upcoming", "in_email"):
            raise SchemaError("Unknown setting.")
        fields = screen["fields"]
        for f in fields:
            if f["id"] == field_id:
                if flag == "searchable" and value and f["control"] == "file":
                    raise SchemaError("File fields cannot be searched.")
                f[flag] = bool(value)
        self._save(screen, {"fields": fields}, user)


def _swap(items: List[dict], item_id: str, direction: int) -> List[dict]:
    items = sorted(items, key=lambda x: x["order"])
    ids = [x["id"] for x in items]
    i = ids.index(item_id)
    j = i + (1 if direction > 0 else -1)
    if 0 <= j < len(items):
        items[i], items[j] = items[j], items[i]
    for n, x in enumerate(items, start=1):
        x["order"] = n
    return items


def _bool(v) -> bool:
    return str(v).lower() in ("1", "true", "on", "yes")


UNIQUE_CONTROLS = ("text", "dropdown", "radio", "date", "datetime", "user")

OPTION_COLORS = ("grey", "red", "amber", "green", "blue", "indigo", "pink")


def parse_bulk(text: str) -> List[str]:
    """Option labels from pasted text: comma- or line-separated, "quoted, values" allowed.
    Blank and repeated entries are dropped (case-insensitive)."""
    import csv
    import io

    out, seen = [], set()
    for row in csv.reader(io.StringIO((text or "").replace("\t", ",")), skipinitialspace=True):
        for cell in row:
            label = cell.strip().strip('"').strip()
            if label and label.lower() not in seen:
                seen.add(label.lower())
                out.append(label[:MAX_LABEL])
    return out[:500]


def merge_bulk(labels: List[str], values: List[str], actives: List[str], colors: List[str], text: str):
    """Append pasted labels not already in the list to the parallel option lists."""
    have = {(l or "").strip().lower() for l in labels}
    labels, values, actives, colors = list(labels), list(values), list(actives), list(colors)
    for label in parse_bulk(text):
        if label.lower() not in have:
            have.add(label.lower())
            labels.append(label)
            values.append("")
            actives.append("1")
            colors.append("")
    return labels, values, actives, colors


def _clean_role(role, control: str) -> str:
    role = (role or "").strip()
    if not role:
        return ""
    if role not in FIELD_ROLES:
        raise SchemaError("Unknown field role.")
    if control not in FIELD_ROLES[role][1]:
        raise SchemaError("The role \u201c%s\u201d needs a field of type: %s." % (
            FIELD_ROLES[role][0], ", ".join(CONTROLS[c][0] for c in FIELD_ROLES[role][1] if c in CONTROLS)))
    return role


def clean_options(labels: List[str], values: List[str], actives: List[str],
                  colors: Optional[List[str]] = None, groups: Optional[List[str]] = None) -> List[dict]:
    """Build the option list from parallel form lists. Values are kept for existing options."""
    out, seen = [], set()
    for i, label in enumerate(labels):
        label = (label or "").strip()
        if not label:
            continue
        value = (values[i] if i < len(values) else "").strip() or slugify(label, "_", 60)
        base, n = value, 2
        while value in seen:
            value, n = "%s_%d" % (base, n), n + 1
        seen.add(value)
        active = (actives[i] if i < len(actives) else "1") == "1"
        color = (colors[i] if colors and i < len(colors) else "") or ""
        group = (groups[i] if groups and i < len(groups) else "") or ""
        out.append({"value": value, "label": label[:MAX_LABEL], "active": active,
                    "color": color if color in OPTION_COLORS else "",
                    "group": group if group in STATUS_GROUPS else ""})
    return out


def column_type(col: dict) -> str:
    """The COLUMN_TYPES key of a stored column."""
    for k, (_, control, data_type) in COLUMN_TYPES.items():
        if col["control"] == control and col["data_type"] == data_type:
            return k
    return "text"


def clean_columns(labels: List[str], keys: List[str], types: List[str], options: List[str],
                  required: List[str], upcoming: Optional[List[str]] = None) -> List[dict]:
    """Build a table field's columns from parallel form lists. Keys are kept for existing
    columns so stored rows keep their meaning."""
    out, seen = [], set()
    for i, label in enumerate(labels):
        label = (label or "").strip()
        if not label:
            continue
        key = (keys[i] if i < len(keys) else "").strip() or slugify(label, "_", 30)
        if not re.match(r"^[a-z]", key):
            key = "c_" + key
        base, n = key, 2
        while key in seen:
            key, n = "%s_%d" % (base, n), n + 1
        seen.add(key)
        ctype = types[i] if i < len(types) and types[i] in COLUMN_TYPES else "text"
        _, control, data_type = COLUMN_TYPES[ctype]
        col = {"key": key, "label": label[:MAX_LABEL], "control": control, "data_type": data_type,
               "required": (required[i] if i < len(required) else "0") == "1" and control != "checkbox",
               "max_char": default_max_char(control) if data_type == "string" else None,
               "options": [],
               "upcoming": control in ("date", "datetime") and (upcoming or [])[i:i + 1] == ["1"]}
        if control in OPTION_CONTROLS:
            raw = options[i] if i < len(options) else ""
            labels_ = [o.strip() for o in raw.split(",") if o.strip()]
            col["options"] = clean_options(labels_, [], [])
            if not col["options"]:
                raise SchemaError("Column %s needs options, separated by commas." % label)
        out.append(col)
    return out[:MAX_COLUMNS]


def _clean_calc(values: Dict, screen: dict, key: str) -> dict:
    """Check a calculated field's two operands and operator. Dates can only be subtracted,
    giving the gap in minutes, hours or days."""
    operands = {f["key"]: f for f in calc_operands(screen, key)}
    a, b = values.get("calc_a") or "", values.get("calc_b") or ""
    op = values.get("calc_op") or ""
    if a not in operands or b not in operands:
        raise SchemaError("Choose the two fields to calculate from.")
    if op not in CALC_OPS:
        raise SchemaError("Choose an operation.")
    dates = [operands[x]["control"] in ("date", "datetime") for x in (a, b)]
    if any(dates):
        if not all(dates) or op != "-":
            raise SchemaError("Dates can only be subtracted from other dates.")
    unit = values.get("calc_unit") if values.get("calc_unit") in CALC_UNITS else "minutes"
    raw = str(values.get("calc_decimals") or "2").strip()
    decimals = int(raw) if raw.isdigit() and int(raw) <= 6 else 2
    return {"calc": {"a": a, "op": op, "b": b, "unit": unit if any(dates) else None, "decimals": decimals}}


def clean_field(values: Dict, screen: dict, existing: Optional[dict]) -> dict:
    label = (values.get("label") or "").strip()
    if not label:
        raise SchemaError("Label is required.")
    if len(label) > MAX_LABEL:
        raise SchemaError("Label must be %d characters or fewer." % MAX_LABEL)

    if existing:
        key, control = existing["key"], existing["control"]
        # Control can change only within compatible types once data may exist.
        requested = values.get("control") or control
        if requested != control and set(CONTROLS[requested][1]) & set(CONTROLS[control][1]):
            control = requested
    else:
        key = (values.get("key") or "").strip().lower() or slugify(label, "_", 40)
        if not KEY_RE.match(key) or key in RESERVED_KEYS:
            raise SchemaError("Field key must start with a letter and use only a-z, 0-9 and _.")
        if any(f["key"] == key for f in screen["fields"]):
            raise SchemaError("Another field already uses the key %r." % key)
        control = values.get("control") or "text"
    if control not in CONTROLS:
        raise SchemaError("Choose an input control.")

    allowed_types = CONTROLS[control][1]
    data_type = values.get("data_type") or allowed_types[0]
    if data_type not in allowed_types:
        data_type = allowed_types[0]

    tab_id = values.get("tab_id")
    if not any(t["id"] == tab_id for t in screen["tabs"]):
        raise SchemaError("Choose a tab.")

    max_char = None
    if data_type == "string" and control not in OPTION_CONTROLS + ("auto_number",):
        raw = str(values.get("max_char") or "").strip()
        if raw:
            if not raw.isdigit() or int(raw) < 1:
                raise SchemaError("Max characters must be a positive whole number.")
            max_char = int(raw)
        else:
            max_char = default_max_char(control)

    width = values.get("width") or DEFAULT_WIDTH.get(control, "third")
    if width not in WIDTHS:
        width = "third"

    field = {
        "key": key, "label": label, "tab_id": tab_id, "control": control,
        "data_type": data_type, "max_char": max_char,
        "required": _bool(values.get("required")) and control not in ("auto_number", "checkbox"),
        "placeholder": (values.get("placeholder") or "").strip()[:120],
        "help": (values.get("help") or "").strip()[:200],
        "width": width,
        "show_in_list": _bool(values.get("show_in_list")),
        "searchable": _bool(values.get("searchable")) and control != "file",
        "fit": _bool(values.get("fit")),
        "transpose": _bool(values.get("transpose")) and control == "table",
        "multiple": _bool(values.get("multiple")) and control == "file",
        # fixed once the record is created
        "locked": _bool(values.get("locked")) and control not in ("auto_number", "calculated"),
        # part of the screen's unique identifier (e.g. Ref ID + Ref Type); always locked too
        "unique": _bool(values.get("unique")) and control in UNIQUE_CONTROLS,
        # listed in the "Email ticket" message (see the screen's Email template page)
        "in_email": _bool(values.get("in_email")),
        # dates shown under Upcoming activity on the dashboard
        "upcoming": _bool(values.get("upcoming")) and control in ("date", "datetime"),
        # what the field means to the tools (FIELD_ROLES); "" = none
        "role": _clean_role(values.get("role"), control),
        "options": [], "prefix": None, "accept": None, "default": None, "columns": [],
    }
    if field["unique"]:
        field["locked"] = True
    if control == "table":
        field["columns"] = values.get("columns") or []
        if not field["columns"]:
            raise SchemaError("Add at least one column to the table.")

    if control == "calculated":
        field.update(_clean_calc(values, screen, key))
        field["required"] = False

    if control in OPTION_CONTROLS:
        field["options"] = values.get("options") or []
        if not [o for o in field["options"] if o["active"]]:
            raise SchemaError("Add at least one active option.")
    if control == "file":
        accept = (values.get("accept") or "").strip().lower()
        exts = [e.strip() for e in accept.replace(";", ",").split(",") if e.strip()]
        exts = [e if e.startswith(".") else "." + e for e in exts]
        if any(not re.match(r"^\.[a-z0-9]{1,10}$", e) for e in exts):
            raise SchemaError("Allowed types must look like .pdf, .docx")
        field["accept"] = ",".join(exts) or None

    raw_default = values.get("default")
    if raw_default not in (None, "") and control not in ("file", "auto_number", "table", "calculated",
                                                         "multiselect", "multidropdown", "user"):
        from .records import coerce_value  # local import avoids a cycle

        value, error = coerce_value(field, str(raw_default))
        if error:
            raise SchemaError("Default value: %s" % error)
        field["default"] = raw_default if data_type in ("date", "datetime") else value
    return field
