"""Field roles: which field of a screen is the status, the priority, the entity, the Ref ID …

The Super Admin sets a field's role on the field form (Portal Management › Screens). Every tool
asks this module for "the <role> field" instead of matching labels itself, so renaming a field,
renaming its options or adding fields never breaks a dashboard, report or search.

A screen whose fields have no role yet still works: the field is guessed from its label or key
(the old behaviour). A field that has another role set is never guessed for this one.
"""
import re
from typing import Iterable, List, Optional

from .screens import FIELD_ROLES, OPTION_CONTROLS, ScreenRepository, role_field

_GUESS = {
    "status": re.compile(r"\bstatus\b", re.I),
    "priority": re.compile(r"priority|severity", re.I),
    "entity": re.compile(r"(responsible|assigned)[\s_]*entity|\bentity\b", re.I),
    "category": re.compile(r"categor", re.I),
    "title": re.compile(r"title|subject|summary", re.I),
    "ref_id": re.compile(r"\bref(erence)?[\s_-]*(id|no|num|number)\b", re.I),
    "ref_type": re.compile(r"\bref(erence)?[\s_-]*type\b", re.I),
    "name": re.compile(r"provider name|entity name|\bname\b", re.I),
    "start": re.compile(r"start|from|begin|occur|detect|open", re.I),
    "end": re.compile(r"end|resol|restor|close|until|to\b", re.I),
    "duration": re.compile(r"duration|downtime|minutes", re.I),
    "go_live": re.compile(r"go.?live", re.I),
}


def controls(role: str) -> tuple:
    return FIELD_ROLES[role][1]


def _name(f: dict) -> str:
    return "%s %s" % (f["label"], f["key"].replace("_", " "))


def field(screen: Optional[dict], role: str, among: Optional[Iterable[dict]] = None,
          allowed: Optional[Iterable[str]] = None, include_archived: bool = False) -> Optional[dict]:
    """The screen's field for this role: the one the Super Admin chose, else a guess from labels.
    among: only consider these fields (e.g. date fields already filtered). allowed: controls."""
    if not screen:
        return None
    ctrls = tuple(allowed) if allowed else controls(role)
    chosen = role_field(screen, role)
    if chosen and chosen["control"] in ctrls:
        return chosen
    pool = list(among) if among is not None else ScreenRepository.fields(screen, include_archived=include_archived)
    rx = _GUESS[role]
    for f in pool:
        if f.get("role") and f["role"] != role:
            continue
        if f["control"] not in ctrls:
            continue
        if role == "status" and f["key"] == "status":
            return f
        if role == "end" and _GUESS["start"].search(f["label"]) and not rx.search(f["label"]):
            continue
        if rx.search(_name(f) if role in ("status", "priority", "entity", "ref_id", "ref_type", "go_live", "title") else f["label"]):
            return f
    return None


def fields_like(screen: Optional[dict], role: str, allowed: Optional[Iterable[str]] = None) -> List[dict]:
    """Every field that serves this role: the chosen one (if any) only, else every guessed match."""
    if not screen:
        return []
    ctrls = tuple(allowed) if allowed else controls(role)
    chosen = role_field(screen, role)
    if chosen:
        return [chosen] if chosen["control"] in ctrls else []
    rx = _GUESS[role]
    return [f for f in ScreenRepository.fields(screen)
            if f["control"] in ctrls and not (f.get("role") and f["role"] != role) and rx.search(_name(f))]


def option_controls() -> tuple:
    return OPTION_CONTROLS
