"""Bulk ticket upload: an Excel file is mapped to a screen's fields, validated row by row and
the rows that pass become tickets.

bulk_uploads    one document per upload: who, which category (create sub menu), the file,
                the mapping, and once validated or imported the counts. Rows and results
                are kept as JSON next to the file under <upload root>/_bulk/<id>/.
bulk_templates  saved mappings, shared with everyone allowed to upload.

A mapping is a plain dict:
    columns      [[excel column, [field key, ...]], ...]  one column can fill several fields
    primary      field key (a text field) used to find duplicates
    date_column  excel column whose date sets the ticket-number month (and the ticket date)
    date_format  "auto" | "dmy" | "mdy"
    owner        username used when the owner column is empty ("" = the uploader)
    fixed        {field key: raw value} for fields not in the file
    lookups      {field key: [[value in file (lower case), option value], ...]}
Lists are used instead of dicts keyed by column names or file values, because those may
hold dots or dollar signs that MongoDB doesn't accept as keys.
"""
import hashlib
import json
import os
import re
import shutil
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from pymongo import DESCENDING

from .screens import MULTI_CONTROLS, OPTION_CONTROLS, ScreenRepository
from .util import oid, utcnow

MAX_ROWS = 2500
OWNER_KEY = "_owner"
OWNER_LABEL = "Owner (built-in)"
NOT_MAPPABLE = ("file", "table", "auto_number", "calculated")
DATE_FORMATS = {"auto": "Auto (Excel dates, YYYY-MM-DD, DD/MM/YYYY)",
                "dmy": "DD/MM/YYYY (day first)", "mdy": "MM/DD/YYYY (month first)"}
DATE_HINTS = {"auto": "DD/MM/YYYY or YYYY-MM-DD", "dmy": "DD/MM/YYYY", "mdy": "MM/DD/YYYY"}
CHECK_LABELS = {"mandatory": "mandatory", "date": "date", "lookup": "lookup", "unique": "unique",
                "length": "length", "user": "user", "number": "number", "primary": "primary",
                "yesno": "yes / no"}
TRUE_WORDS = {"1", "true", "yes", "y", "x", "on"}
FALSE_WORDS = {"0", "false", "no", "n", "off"}


class BulkError(Exception):
    pass


def norm(text) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def plain(value) -> str:
    """A file value as the text the user sees in Excel."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


# ---------------------------------------------------------------- reading the file
def _cell(value):
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        return value.strip()
    return value


def _blank(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def read_workbook(path: str, sheet: str = "") -> Dict:
    """{sheets, sheet, headers, rows} where rows are [{"n": excel row, "v": [cells]}].

    The first non-empty row holds the column names. Only columns that hold data in at
    least one row are kept, and empty rows are left out, so a sheet formatted across all
    16,384 columns still reads as the columns actually used. More than MAX_ROWS data
    rows is refused."""
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except Exception:
        raise BulkError("This isn't an Excel workbook Pulse can read. Save it as .xlsx and try again.")
    try:
        ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.worksheets[0]
        head_row, head = 0, []
        for n, values in enumerate(ws.iter_rows(values_only=True), start=1):
            used = [i for i, v in enumerate(values) if not _blank(v)]
            if used:
                head_row, head = n, list(values[:used[-1] + 1])
                break
        if not head_row:
            raise BulkError("The sheet is empty. The first row must hold the column names.")
        width = len(head)
        raw_rows: List[Dict] = []
        filled = [False] * width
        for n, values in enumerate(ws.iter_rows(min_row=head_row + 1, max_col=width, values_only=True),
                                   start=head_row + 1):
            cells = [_cell(v) for v in values[:width]]
            marks = [not _blank(c) for c in cells]
            if not any(marks):
                continue
            if len(raw_rows) >= MAX_ROWS:
                raise BulkError("The sheet has more than %s rows. Split it into files of at most %s rows."
                                % ("{:,}".format(MAX_ROWS), "{:,}".format(MAX_ROWS)))
            for i, m in enumerate(marks):
                if m:
                    filled[i] = True
            raw_rows.append({"n": n, "v": cells + [None] * (width - len(cells))})
        names = list(wb.sheetnames)
        current = ws.title
    finally:
        wb.close()
    if not raw_rows:
        raise BulkError("The sheet has column names but no rows to upload.")
    keep = [i for i in range(width) if filled[i]]
    headers: List[str] = []
    seen: Dict[str, int] = {}
    for i in keep:
        name = plain(_cell(head[i])) or "Column %s" % get_column_letter(i + 1)
        seen[name] = seen.get(name, 0) + 1
        headers.append(name if seen[name] == 1 else "%s (%d)" % (name, seen[name]))
    rows = [{"n": r["n"], "v": [r["v"][i] for i in keep]} for r in raw_rows]
    return {"sheets": names, "sheet": current, "headers": headers, "rows": rows,
            "dropped": width - len(keep)}


# ---------------------------------------------------------------- fields and mapping
def mappable_fields(screen: dict) -> List[dict]:
    """Fields a column can fill, in form order, plus the built-in owner."""
    out = [f for f in ScreenRepository.fields(screen) if f["control"] not in NOT_MAPPABLE]
    return out + [{"key": OWNER_KEY, "label": OWNER_LABEL, "control": "user", "data_type": "user",
                   "required": False, "builtin": True}]


def field_map(screen: dict) -> Dict[str, dict]:
    return {f["key"]: f for f in mappable_fields(screen)}


def is_text(field: dict) -> bool:
    return field.get("control") == "text" and field.get("data_type") == "string"


def skipped_required(screen: dict) -> List[dict]:
    """Mandatory fields a bulk upload can't fill (files and tables)."""
    return [f for f in ScreenRepository.fields(screen) if f.get("required") and f["control"] in ("file", "table")]


def empty_mapping() -> Dict:
    return {"columns": [], "primary": "", "date_column": "", "date_format": "auto", "owner": "",
            "fixed": {}, "lookups": {}}


def columns_of(mapping: Dict) -> Dict[str, List[str]]:
    return {c: list(keys) for c, keys in mapping.get("columns", [])}


def auto_map(headers: List[str], screen: dict) -> Dict:
    """Columns matched to fields by name (label or key, case and punctuation ignored)."""
    fields = mappable_fields(screen)
    by_name: Dict[str, str] = {}
    for f in fields:
        for name in (f["label"], f["key"]):
            by_name.setdefault(norm(name), f["key"])
    by_name.setdefault("owner", OWNER_KEY)
    used = set()
    mapping = empty_mapping()
    for h in headers:
        key = by_name.get(norm(h))
        if key and key not in used:
            used.add(key)
            mapping["columns"].append([h, [key]])
    fmap = field_map(screen)
    texts = [k for _, keys in mapping["columns"] for k in keys if is_text(fmap[k])]
    if texts:
        mapping["primary"] = texts[0]
    dates = [c for c, keys in mapping["columns"] if any(fmap[k]["control"] in ("date", "datetime") for k in keys)]
    if dates:
        mapping["date_column"] = dates[0]
    return mapping


def from_template(template: dict, headers: List[str], screen: dict) -> Dict:
    """A saved template applied to a file: columns are matched by name; the rest is kept."""
    fmap = field_map(screen)
    by_norm = {norm(h): h for h in headers}
    mapping = empty_mapping()
    saved = template.get("mapping", {})
    for col, keys in saved.get("columns", []):
        header = col if col in headers else by_norm.get(norm(col))
        keys = [k for k in keys if k in fmap]
        if header and keys:
            mapping["columns"].append([header, keys])
    date_col = saved.get("date_column", "")
    mapping["date_column"] = date_col if date_col in headers else by_norm.get(norm(date_col), "")
    for k in ("primary", "date_format", "owner"):
        mapping[k] = saved.get(k, mapping[k])
    mapping["fixed"] = {k: v for k, v in (saved.get("fixed") or {}).items() if k in fmap}
    mapping["lookups"] = {k: v for k, v in (saved.get("lookups") or {}).items() if k in fmap}
    return mapping


def mapping_problems(mapping: Dict, screen: dict, headers: List[str]) -> List[str]:
    """What stops a mapping from being validated (shown on the mapping step)."""
    fmap = field_map(screen)
    problems = []
    source: Dict[str, str] = {}
    for col, keys in mapping.get("columns", []):
        for k in keys:
            if k in source:
                problems.append("%s is filled from two columns (“%s” and “%s”). Pick one."
                                % (fmap[k]["label"], source[k], col))
            source[k] = col
    if not source:
        problems.append("Map at least one column.")
    primary = mapping.get("primary")
    if not primary or primary not in fmap or not is_text(fmap[primary]):
        problems.append("Pick the primary field: a text field used to find duplicates.")
    elif primary not in source:
        problems.append("The primary field must be filled from a column.")
    if not mapping.get("date_column") or mapping["date_column"] not in headers:
        problems.append("Pick the date column that sets the ticket number month.")
    for f in mappable_fields(screen):
        if f.get("required") and f["key"] not in source and not (mapping.get("fixed") or {}).get(f["key"]):
            problems.append("%s is mandatory: map a column to it or give it a fixed value." % f["label"])
    return problems


def mapping_hash(mapping: Dict, sheet: str, file_sig: str) -> str:
    blob = json.dumps([mapping, sheet, file_sig], sort_keys=True, default=str)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- values
def split_multi(raw: str) -> List[str]:
    return [p.strip() for p in re.split(r"[,;\n|]", raw) if p.strip()]


def lookup_dict(mapping: Dict, key: str) -> Dict[str, str]:
    return {raw: value for raw, value in (mapping.get("lookups") or {}).get(key, [])}


def auto_option(field: dict, raw: str) -> Optional[str]:
    """The option a value in the file names (label or stored value, case ignored)."""
    n = norm(raw)
    for o in field.get("options", []):
        if o.get("active", True) and n and n in (norm(o["label"]), norm(o["value"])):
            return o["value"]
    return None


def lookup_rows(mapping: Dict, screen: dict, data: Dict) -> List[Dict]:
    """For each dropdown-type field filled from a column: the distinct values in the file,
    how many rows use each, and the option it maps to (saved, else matched by name)."""
    fmap = field_map(screen)
    cols = data["headers"]
    out = []
    for col, keys in mapping.get("columns", []):
        if col not in cols:
            continue
        idx = cols.index(col)
        for k in keys:
            f = fmap.get(k)
            if not f or f["control"] not in OPTION_CONTROLS:
                continue
            counts: Dict[str, Tuple[str, int]] = {}
            for r in data["rows"]:
                raw = plain(r["v"][idx])
                parts = split_multi(raw) if f["control"] in MULTI_CONTROLS else ([raw] if raw else [])
                for p in parts:
                    low = p.lower()
                    first, n = counts.get(low, (p, 0))
                    counts[low] = (first, n + 1)
            saved = lookup_dict(mapping, k)
            active = {o["value"] for o in f.get("options", []) if o.get("active", True)}
            values = []
            for low, (shown, n) in sorted(counts.items(), key=lambda x: -x[1][1]):
                chosen = saved.get(low) if saved.get(low) in active else None
                auto = auto_option(f, shown)
                state = "mapped" if chosen and chosen != auto else ("matched" if (chosen or auto) else "missing")
                values.append({"raw": shown, "low": low, "count": n, "option": chosen or auto or "",
                               "auto": auto or "", "state": state})
            out.append({"field": f, "column": col, "values": values,
                        "missing": sum(1 for v in values if v["state"] == "missing")})
    return out


_TIME_PARTS = ["", " %H:%M", " %H:%M:%S", " %I:%M %p", " %I:%M:%S %p", " %I:%M%p"]


def _formats(order: str) -> List[str]:
    out = []
    for sep in ("/", "-", "."):
        d = {"dmy": ["%d{0}%m{0}%Y", "%d{0}%m{0}%y"], "mdy": ["%m{0}%d{0}%Y", "%m{0}%d{0}%y"]}[order]
        for base in d:
            out += [base.format(sep) + t for t in _TIME_PARTS]
    for base in ("%d-%b-%Y", "%d %b %Y", "%d-%B-%Y", "%d %B %Y", "%b %d %Y", "%b %d, %Y"):
        out += [base + t for t in _TIME_PARTS]
    return out


ISO_FORMATS = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S",
               "%Y-%m-%dT%H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d"]
FORMATS = {"dmy": ISO_FORMATS + _formats("dmy"), "mdy": ISO_FORMATS + _formats("mdy")}
FORMATS["auto"] = FORMATS["dmy"]


def parse_date(raw, fmt: str = "auto") -> Optional[datetime]:
    """A date or date and time from the file (portal time zone, naive)."""
    if raw in (None, ""):
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if 20000 < raw < 80000:  # an Excel day number that wasn't formatted as a date
            return datetime(1899, 12, 30) + timedelta(days=float(raw))
        return None
    text = re.sub(r"\s+", " ", str(raw).strip())
    text = re.sub(r"(?i)\s*(am|pm)$", lambda m: " " + m.group(1).upper(), text)
    for pattern in FORMATS.get(fmt, FORMATS["auto"]):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def _users() -> Dict[str, Dict]:
    from .records import user_directory

    return user_directory()


def match_user(raw: str) -> Optional[str]:
    """An active user named by username or display name (case ignored)."""
    low = raw.strip().lower()
    for username, u in _users().items():
        if u.get("active") and low in (username.lower(), (u.get("name") or "").lower()):
            return username
    return None


def convert(field: dict, raw, mapping: Dict) -> Tuple[object, Optional[str], str]:
    """(value, problem, check) for one cell going into one field."""
    text = plain(raw)
    control, dt = field["control"], field.get("data_type")
    if text == "":
        return None, None, ""
    if control == "user":
        user = match_user(text)
        return (user, None, "") if user else (None, "No active user “%s”" % text, "user")
    if control in OPTION_CONTROLS:
        saved = lookup_dict(mapping, field["key"])
        active = {o["value"] for o in field.get("options", []) if o.get("active", True)}
        parts = split_multi(text) if control in MULTI_CONTROLS else [text]
        values = []
        for p in parts:
            v = saved.get(p.lower())
            v = v if v in active else auto_option(field, p)
            if not v:
                return None, "No %s option is mapped to “%s”" % (field["label"], p), "lookup"
            if v not in values:
                values.append(v)
        return (values if control in MULTI_CONTROLS else values[0]), None, ""
    if control == "checkbox" or dt == "boolean":
        if text.lower() in TRUE_WORDS:
            return True, None, ""
        if text.lower() in FALSE_WORDS:
            return False, None, ""
        return None, "Use Yes or No", "yesno"
    if dt in ("date", "datetime"):
        when = parse_date(raw, mapping.get("date_format", "auto"))
        if when is None:
            return None, "Not a valid date (use %s)" % DATE_HINTS.get(mapping.get("date_format"), DATE_HINTS["auto"]), "date"
        return (datetime(when.year, when.month, when.day) if dt == "date" else when), None, ""
    if dt == "integer":
        if not re.match(r"^-?\d+$", text):
            return None, "Not a whole number", "number"
        return int(text), None, ""
    if dt == "decimal":
        try:
            return float(text), None, ""
        except ValueError:
            return None, "Not a number", "number"
    value = text if control not in ("textarea", "markdown") else str(raw)
    limit = field.get("max_char")
    if limit and len(value) > limit:
        return None, "%s characters; the field allows %s" % ("{:,}".format(len(value)), limit), "length"
    return value, None, ""


def fixed_value(field: dict, raw: str) -> Tuple[object, Optional[str]]:
    """A fixed value typed or picked on the mapping step."""
    raw = (raw or "").strip()
    if not raw:
        return None, None
    if field["control"] in OPTION_CONTROLS:
        active = {o["value"] for o in field.get("options", []) if o.get("active", True)}
        if raw not in active:
            return None, "Pick one of the options."
        return ([raw] if field["control"] in MULTI_CONTROLS else raw), None
    if field.get("data_type") in ("date", "datetime") and raw.lower() == "today":
        from .timefmt import now_local

        now = now_local().replace(tzinfo=None, second=0, microsecond=0)
        return (datetime(now.year, now.month, now.day) if field["data_type"] == "date" else now), None
    value, problem, _ = convert(field, raw, {"date_format": "auto"})
    return value, problem


def to_utc(local_naive: datetime) -> datetime:
    from .timefmt import tz

    return local_naive.replace(tzinfo=tz()).astimezone(timezone.utc)


# ---------------------------------------------------------------- validation
def validate(db, screen: dict, data: Dict, mapping: Dict) -> Dict:
    """Check every row. Returns a result with the rows that pass ("ok", with the values to
    save), duplicates (skipped) and failures (each problem with column, value and reason)."""
    fmap = field_map(screen)
    headers = data["headers"]
    cols = columns_of(mapping)
    source = {k: c for c, keys in cols.items() for k in keys}
    fixed = {}
    for k, raw in (mapping.get("fixed") or {}).items():
        if k in fmap:  # used when the field isn't in the file or its cell is empty
            value, _ = fixed_value(fmap[k], raw)
            if value not in (None, "", []):
                fixed[k] = value
    required = [f for f in mappable_fields(screen) if f.get("required")]
    primary = mapping.get("primary", "")
    date_idx = headers.index(mapping["date_column"]) if mapping.get("date_column") in headers else None
    uniq = [f for f in ScreenRepository.fields(screen) if f.get("unique")]
    rows = []
    for r in data["rows"]:
        values, problems = {}, []
        for col, keys in cols.items():
            if col not in headers:
                continue
            raw = r["v"][headers.index(col)]
            for k in keys:
                f = fmap.get(k)
                if not f:
                    continue
                value, problem, check = convert(f, raw, mapping)
                if problem:
                    problems.append({"column": col, "field": f["label"], "value": plain(raw)[:120],
                                     "reason": problem, "check": check})
                elif value not in (None, "", []):
                    values[k] = value
        for k, v in fixed.items():
            values.setdefault(k, v)
        failed_fields = {p["field"] for p in problems}
        for f in required:
            if values.get(f["key"]) in (None, "", []) and f["label"] not in failed_fields:
                problems.append({"column": source.get(f["key"], "—"), "field": f["label"], "value": "",
                                 "reason": "%s is mandatory" % f["label"], "check": "mandatory"})
        when = parse_date(r["v"][date_idx], mapping.get("date_format", "auto")) if date_idx is not None else None
        if when is None:
            raw = plain(r["v"][date_idx]) if date_idx is not None else ""
            if not any(p["column"] == mapping.get("date_column") and p["check"] == "date" for p in problems):
                problems.append({"column": mapping.get("date_column", ""), "field": "Ticket number month",
                                 "value": raw, "reason": "Not a valid date; it's needed for the ticket number"
                                 if raw else "Empty; the date is needed for the ticket number", "check": "date"})
        key = values.get(primary)
        if primary and not key and not any(p["field"] == fmap.get(primary, {}).get("label") for p in problems):
            problems.append({"column": source.get(primary, "—"), "field": fmap[primary]["label"] if primary in fmap else "",
                             "value": "", "reason": "Primary field is empty, so duplicates can't be checked",
                             "check": "primary"})
        owner = values.pop(OWNER_KEY, None)
        rows.append({"n": r["n"], "values": values, "owner": owner, "when": when,
                     "key": str(key).strip() if key else "", "problems": problems})

    # duplicates: already in Pulse, or repeated in the file (the first row is kept)
    existing = _existing(db, screen, primary, [x["key"] for x in rows if x["key"]])
    seen: Dict[str, int] = {}
    taken = _taken(db, screen, uniq, rows)
    in_file_uniq: Dict[tuple, int] = {}
    ok, dups, fails = [], [], []
    for x in rows:
        low = x["key"].casefold()
        if low and low in existing:
            num, rid = existing[low]
            dups.append({"row": x["n"], "key": x["key"], "why": "pulse", "number": num, "record_id": rid})
            continue
        if low and low in seen:
            dups.append({"row": x["n"], "key": x["key"], "why": "file", "first_row": seen[low]})
            continue
        if low:
            seen[low] = x["n"]
        if not x["problems"] and uniq:
            combo = _combo(uniq, x["values"])
            if combo:
                label = " + ".join(f["label"] for f in uniq)
                shown = " · ".join(plain(x["values"].get(f["key"])) for f in uniq)
                if combo in taken:
                    x["problems"].append({"column": " + ".join(source.get(f["key"], "—") for f in uniq),
                                          "field": label, "value": shown,
                                          "reason": "Already used by %s" % taken[combo], "check": "unique"})
                elif combo in in_file_uniq:
                    x["problems"].append({"column": " + ".join(source.get(f["key"], "—") for f in uniq),
                                          "field": label, "value": shown,
                                          "reason": "Same as row %d of the file" % in_file_uniq[combo],
                                          "check": "unique"})
                else:
                    in_file_uniq[combo] = x["n"]
        if x["problems"]:
            fails.append({"row": x["n"], "key": x["key"], "problems": x["problems"]})
        else:
            ok.append(x)
    months: Dict[str, int] = {}
    for x in ok:
        m = x["when"].strftime("%Y-%m")
        months[m] = months.get(m, 0) + 1
    return {"total": len(rows), "ok": ok, "dups": dups, "fails": fails,
            "problems": sum(len(f["problems"]) for f in fails), "months": dict(sorted(months.items()))}


def _variants(values: List[str]) -> List[str]:
    out = set()
    for v in values:
        out.update({v, v.lower(), v.upper(), v.title(), v.capitalize()})
    return list(out)


def _existing(db, screen: dict, primary: str, keys: List[str]) -> Dict[str, Tuple[str, object]]:
    """casefolded primary value -> (ticket number, id) for tickets already in Pulse."""
    if not primary or not keys:
        return {}
    out: Dict[str, Tuple[str, object]] = {}
    wanted = {k.casefold() for k in keys}
    field = "data." + primary
    variants = _variants(keys)
    for i in range(0, len(variants), 2000):
        q = {"screen_id": screen["_id"], "deleted": {"$ne": True}, field: {"$in": variants[i:i + 2000]}}
        for rec in db.records.find(q, {"number": 1, field: 1}):
            v = str((rec.get("data") or {}).get(primary) or "").strip().casefold()
            if v in wanted:
                out.setdefault(v, (rec.get("number"), rec["_id"]))
    # values stored with other casing or spaces: one regex pass for the ones not found yet
    missing = [k for k in keys if k.casefold() not in out]
    for i in range(0, len(missing), 200):
        chunk = missing[i:i + 200]
        rx = "^\\s*(%s)\\s*$" % "|".join(re.escape(k) for k in chunk)
        q = {"screen_id": screen["_id"], "deleted": {"$ne": True}, field: {"$regex": rx, "$options": "i"}}
        for rec in db.records.find(q, {"number": 1, field: 1}):
            v = str((rec.get("data") or {}).get(primary) or "").strip().casefold()
            out.setdefault(v, (rec.get("number"), rec["_id"]))
    return out


def _combo(uniq: List[dict], values: Dict) -> Optional[tuple]:
    parts = []
    for f in uniq:
        v = values.get(f["key"])
        if v in (None, "", []):
            return None
        parts.append(v.strip().casefold() if isinstance(v, str) else v)
    return tuple(parts)


def _taken(db, screen: dict, uniq: List[dict], rows: List[dict]) -> Dict[tuple, str]:
    """Unique-identifier combinations already used by tickets of the screen."""
    if not uniq:
        return {}
    first = uniq[0]["key"]
    vals = [x["values"].get(first) for x in rows if x["values"].get(first) not in (None, "", [])]
    if not vals:
        return {}
    texts = [v for v in vals if isinstance(v, str)]
    others = [v for v in vals if not isinstance(v, str)]
    q_vals = _variants(texts) + others
    out: Dict[tuple, str] = {}
    proj = {"number": 1, **{"data." + f["key"]: 1 for f in uniq}}
    for i in range(0, len(q_vals), 2000):
        q = {"screen_id": screen["_id"], "deleted": {"$ne": True}, "data." + first: {"$in": q_vals[i:i + 2000]}}
        for rec in db.records.find(q, proj):
            combo = _combo(uniq, rec.get("data") or {})
            if combo:
                out.setdefault(combo, rec.get("number") or "another ticket")
    return out


# ---------------------------------------------------------------- storage
class BulkRepository:
    def __init__(self, db, upload_root: str):
        self.db = db
        self.root = os.path.join(upload_root, "_bulk")

    @staticmethod
    def ensure_indexes(db) -> None:
        db.bulk_uploads.create_index([("created_at", DESCENDING)], name="created")
        db.bulk_uploads.create_index([("username", 1), ("created_at", DESCENDING)], name="user_created")
        db.bulk_templates.create_index([("name_lower", 1)], name="name")

    # files kept per upload
    def folder(self, upload: dict) -> str:
        return os.path.join(self.root, str(upload["_id"]))

    def source_path(self, upload: dict) -> str:
        return os.path.join(self.folder(upload), "source.xlsx")

    def _json(self, upload: dict, name: str):
        path = os.path.join(self.folder(upload), name)
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def _write(self, upload: dict, name: str, payload) -> None:
        os.makedirs(self.folder(upload), exist_ok=True)
        with open(os.path.join(self.folder(upload), name), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, default=str)

    def rows(self, upload: dict) -> Optional[Dict]:
        return self._json(upload, "rows.json")

    def summary(self, upload: dict) -> Optional[Dict]:
        """The last validation or import result as stored (failures and duplicates)."""
        return self._json(upload, "result.json")

    # uploads
    def get(self, upload_id) -> Optional[dict]:
        _id = oid(upload_id)
        return self.db.bulk_uploads.find_one({"_id": _id}) if _id else None

    def start(self, user, menu: dict, parent: dict, screen: dict, filename: str, stream,
              template: Optional[dict] = None) -> dict:
        doc = {"username": user.username, "user_name": getattr(user, "display_name", user.username),
               "menu_id": menu["_id"], "parent_id": parent["_id"], "screen_id": screen["_id"],
               "category": "%s %s" % (parent.get("emoji") or "", parent["name"]),
               "template_id": template["_id"] if template else None,
               "template_name": template["name"] if template else "",
               "status": "draft", "created_at": utcnow(), "updated_at": utcnow()}
        doc["_id"] = self.db.bulk_uploads.insert_one(doc).inserted_id
        try:
            self.replace_file(doc, filename, stream, screen, template)
        except BulkError:
            self.discard(doc)
            raise
        return self.get(doc["_id"])

    def replace_file(self, upload: dict, filename: str, stream, screen: dict,
                     template: Optional[dict] = None) -> None:
        if not filename.lower().endswith((".xlsx", ".xlsm")):
            raise BulkError("Upload an Excel .xlsx file.")
        os.makedirs(self.folder(upload), exist_ok=True)
        tmp = os.path.join(self.folder(upload), "incoming.xlsx")
        stream.save(tmp)
        try:
            parsed = read_workbook(tmp)
        except BulkError:
            os.remove(tmp)
            raise
        os.replace(tmp, self.source_path(upload))
        self._store_parsed(upload, parsed, filename, screen, template)

    def change_sheet(self, upload: dict, sheet: str, screen: dict) -> None:
        parsed = read_workbook(self.source_path(upload), sheet)
        self._store_parsed(upload, parsed, upload.get("filename", ""), screen, None)

    def _store_parsed(self, upload: dict, parsed: Dict, filename: str, screen: dict,
                      template: Optional[dict]) -> None:
        self._write(upload, "rows.json", {"headers": parsed["headers"], "rows": parsed["rows"]})
        old = upload.get("mapping")
        if template:
            mapping = from_template(template, parsed["headers"], screen)
        elif old:  # a new file keeps the mapping of the columns it still has
            mapping = dict(old, columns=[[c, k] for c, k in old.get("columns", []) if c in parsed["headers"]])
            if mapping.get("date_column") not in parsed["headers"]:
                mapping["date_column"] = ""
        else:
            mapping = auto_map(parsed["headers"], screen)
        with open(self.source_path(upload), "rb") as fh:
            sig = hashlib.sha1(fh.read()).hexdigest()
        changes = {"filename": filename, "sheets": parsed["sheets"], "sheet": parsed["sheet"],
                   "headers": parsed["headers"], "row_count": len(parsed["rows"]), "file_sig": sig,
                   "dropped_columns": parsed.get("dropped", 0),
                   "mapping": mapping, "validated_hash": None, "updated_at": utcnow()}
        self.db.bulk_uploads.update_one({"_id": upload["_id"]}, {"$set": changes})
        upload.update(changes)

    def save_mapping(self, upload: dict, mapping: Dict) -> None:
        self.db.bulk_uploads.update_one({"_id": upload["_id"]}, {"$set": {
            "mapping": mapping, "updated_at": utcnow()}})
        upload["mapping"] = mapping

    def current_hash(self, upload: dict) -> str:
        return mapping_hash(upload.get("mapping") or {}, upload.get("sheet", ""), upload.get("file_sig", ""))

    def is_validated(self, upload: dict) -> bool:
        return bool(upload.get("validated_hash")) and upload["validated_hash"] == self.current_hash(upload)

    def store_result(self, upload: dict, result: Dict, status: str = "validated", extra: Optional[Dict] = None) -> None:
        stored = {"fails": result["fails"], "dups": result["dups"], "months": result["months"],
                  "created": (extra or {}).get("created", [])}
        self._write(upload, "result.json", stored)
        changes = {"status": status, "validated_hash": self.current_hash(upload), "validated_at": utcnow(),
                   "counts": {"total": result["total"], "ok": len(result["ok"]), "dups": len(result["dups"]),
                              "fails": len(result["fails"]), "problems": result["problems"]},
                   "updated_at": utcnow()}
        changes.update({k: v for k, v in (extra or {}).items() if k != "created"})
        self.db.bulk_uploads.update_one({"_id": upload["_id"]}, {"$set": changes})
        upload.update(changes)

    def discard(self, upload: dict) -> None:
        shutil.rmtree(self.folder(upload), ignore_errors=True)
        self.db.bulk_uploads.delete_one({"_id": upload["_id"], "status": {"$ne": "imported"}})

    def history(self, username: Optional[str], parent_ids: Optional[List] = None) -> List[dict]:
        """Imported uploads (of the parent menus given) plus this user's own drafts."""
        imported: Dict = {"status": "imported"}
        if parent_ids is not None:
            imported["parent_id"] = {"$in": list(parent_ids)}
        q = {"$or": [imported, {"username": username, "status": {"$ne": "imported"}}]} if username else imported
        return list(self.db.bulk_uploads.find(q).sort("created_at", DESCENDING).limit(2000))

    # templates
    def templates(self, parent_ids: Optional[List] = None) -> List[dict]:
        q = {"parent_id": {"$in": list(parent_ids)}} if parent_ids is not None else {}
        return list(self.db.bulk_templates.find(q).sort("name_lower", 1))

    def template(self, template_id) -> Optional[dict]:
        _id = oid(template_id)
        return self.db.bulk_templates.find_one({"_id": _id}) if _id else None

    def save_template(self, upload: dict, name: str, user, may_replace) -> Tuple[dict, bool]:
        """Save the upload's mapping under a name. A template of the same name is replaced
        when may_replace(template) allows it. Returns (template, replaced)."""
        name = re.sub(r"\s+", " ", (name or "").strip())
        if not name:
            raise BulkError("Give the template a name.")
        if len(name) > 80:
            raise BulkError("Keep the template name under 80 characters.")
        now = utcnow()
        doc = {"name": name, "name_lower": name.lower(), "menu_id": upload["menu_id"],
               "parent_id": upload["parent_id"], "screen_id": upload["screen_id"],
               "category": upload.get("category", ""), "mapping": upload.get("mapping") or {},
               "headers": upload.get("headers", []), "updated_at": now,
               "updated_by": user.username, "updated_by_name": getattr(user, "display_name", user.username)}
        same = self.db.bulk_templates.find_one({"name_lower": name.lower()})
        if same:
            if not may_replace(same):
                raise BulkError("A template called “%s” already exists. Pick another name." % name)
            self.db.bulk_templates.update_one({"_id": same["_id"]}, {"$set": doc})
            tpl, replaced = dict(same, **doc), True
        else:
            doc.update(created_at=now, created_by=user.username,
                       created_by_name=getattr(user, "display_name", user.username))
            doc["_id"] = self.db.bulk_templates.insert_one(doc).inserted_id
            tpl, replaced = doc, False
        self.db.bulk_uploads.update_one({"_id": upload["_id"]}, {"$set": {
            "template_id": tpl["_id"], "template_name": tpl["name"]}})
        upload.update(template_id=tpl["_id"], template_name=tpl["name"])
        return tpl, replaced

    def used_template(self, template_id) -> None:
        if template_id:
            self.db.bulk_templates.update_one({"_id": template_id}, {"$set": {"last_used_at": utcnow()}})

    def delete_template(self, template: dict) -> None:
        self.db.bulk_templates.delete_one({"_id": template["_id"]})


# ---------------------------------------------------------------- import
def import_rows(db, records, screen: dict, upload: dict, result: Dict, user, acronym: str) -> List[Dict]:
    """Create a ticket for each passing row. The ticket number and ticket date come from
    the row's date column. Returns [{row, number, id}] in file order."""
    owner_default = (upload.get("mapping") or {}).get("owner") or None
    created = []
    for x in result["ok"]:
        at = to_utc(x["when"])
        doc = records.create(screen, dict(x["values"]), {}, user, acronym=acronym,
                             menu_id=upload["menu_id"], owner=x["owner"] or owner_default,
                             at=at, via={"bulk_id": upload["_id"], "row": x["n"]})
        created.append({"row": x["n"], "number": doc["number"], "id": str(doc["_id"])})
    return created


def report_rows(data: Dict, stored: Dict) -> Tuple[List[str], List[List]]:
    """The file's rows with what happened to each: status, ticket number, problems."""
    headers = data["headers"]
    fails = {f["row"]: f for f in stored.get("fails", [])}
    dups = {d["row"]: d for d in stored.get("dups", [])}
    made = {c["row"]: c for c in stored.get("created", [])}
    out = []
    for r in data["rows"]:
        n = r["n"]
        if n in made:
            status, number, why = "Created", made[n]["number"], ""
        elif n in dups:
            d = dups[n]
            status, number = "Duplicate · skipped", d.get("number") or ""
            why = "Already in Pulse as %s" % d.get("number") if d["why"] == "pulse" \
                else "Same primary value as row %s" % d.get("first_row")
        elif n in fails:
            status, number = "Failed", ""
            why = "; ".join("%s → %s: %s%s" % (p["column"], p["field"], p["reason"],
                                                (" (value: %s)" % p["value"]) if p["value"] else "")
                            for p in fails[n]["problems"])
        else:
            status, number, why = ("Not imported" if stored.get("imported") else "Will be created"), "", ""
        out.append([n, status, number, why] + [plain(v) if not isinstance(v, (int, float)) else v
                                               for v in r["v"]])
    return ["Excel row", "Result", "Ticket number", "Problems"] + headers, out
