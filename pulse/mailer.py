"""Email ticket: share a record's details by mail (design "Aurora card").

Only the fields ticked "Include in email" on the screen (Portal Management > screen >
Email template) are listed, in form order. The message only shares the ticket's current
details; it never describes a change. The logo travels as an inline image (cid:pulse-logo)
so mail clients that block data: URLs still show it.
"""
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Dict, List, Optional

from flask import render_template

from . import timefmt
from .records import display_value, table_rows
from .screens import OPTION_CONTROLS, ScreenRepository

LOGO_CID = "pulse-logo"
MAX_RECIPIENTS = 50


class MailError(RuntimeError):
    pass


def enabled(cfg: dict) -> bool:
    mail = cfg.get("mail") or {}
    return bool(mail.get("host") and mail.get("from_address"))


def _chip(field: dict, value) -> Optional[Dict]:
    """Colours for a status/priority-like option, matching the portal's chip colours."""
    if field["control"] not in ("dropdown", "radio") or value in (None, ""):
        return None
    palette = {"red": ("#ffe7e9", "#c8102e"), "amber": ("#fff4dc", "#9a6100"), "green": ("#e3f8ef", "#007a4d"),
               "blue": ("#e6f0ff", "#1f5fbf"), "indigo": ("#efeaff", "#4434d4"), "pink": ("#ffe8f3", "#b4236c"),
               "grey": ("#eef0f4", "#475569")}
    opt = next((o for o in field.get("options", []) if o["value"] == value), None)
    color = (opt or {}).get("color") or ("indigo" if field["key"] == "status" else "")
    if not color or color not in palette:
        return None
    return {"bg": palette[color][0], "fg": palette[color][1]}


def email_rows(screen: dict, record: dict) -> List[Dict]:
    """[{label, text, chip, table, long}] for the fields ticked for email."""
    data = record.get("data", {})
    out = []
    for f in ScreenRepository.email_fields(screen):
        value = data.get(f["key"])
        row = {"label": f["label"], "text": "", "chip": None, "table": None,
               "long": f["control"] in ("textarea", "markdown")}
        if f["control"] == "table":
            rows = table_rows(f, value)
            if rows:
                row["table"] = {"head": [c["label"] for c in f.get("columns", [])], "rows": rows}
        elif f["control"] == "auto_number":
            row["text"] = record.get("number") or ""
        else:
            row["text"] = display_value(f, value)
            if f["control"] in OPTION_CONTROLS:
                row["chip"] = _chip(f, value)
        if not row["text"] and not row["table"]:
            row["text"] = "—"
        out.append(row)
    return out


PLACEHOLDER_RX = re.compile(r"\{([A-Za-z0-9_]+)\}")
BUILTIN_PLACEHOLDERS = [("number", "Ticket number"), ("title", "Ticket title"), ("track", "Track (parent menu)"),
                        ("screen", "Screen name")]


def subject_placeholders(screen: dict) -> List:
    """(key, label) of everything a subject can show: the built-ins, then every field."""
    fields = [(f["key"], f["label"]) for f in ScreenRepository.fields(screen)
              if f["control"] not in ("file", "table") and f["key"] not in dict(BUILTIN_PLACEHOLDERS)]
    return BUILTIN_PLACEHOLDERS + fields


def subject_values(screen: dict, record: dict, title: str, track: str) -> Dict[str, str]:
    values = {"number": record.get("number") or "", "title": title or screen["record_label"],
              "track": track or screen["name"], "screen": screen["name"]}
    data = record.get("data") or {}
    for f in ScreenRepository.fields(screen):
        if f["control"] in ("file", "table") or f["key"] in values:
            continue
        values[f["key"]] = re.sub(r"\s+", " ", display_value(f, data.get(f["key"])) or "").strip()
    return values


def render_subject(pattern: str, values: Dict[str, str]) -> str:
    """Fill {placeholders} in order; free text stays as typed. Unknown names become empty."""
    text = PLACEHOLDER_RX.sub(lambda m: str(values.get(m.group(1), "")), pattern or "")
    return re.sub(r"\s+", " ", text).strip()[:250]


def subject_for(screen: dict, record: dict, title: str, track: str) -> str:
    pattern = ScreenRepository.email_settings(screen)["subject"]
    values = subject_values(screen, record, title, track)
    return render_subject(pattern, values) or "%s · %s" % (values["number"], values["title"])


def build(screen: dict, record: dict, *, title: str, track: str, track_emoji: str, sender: str,
          note: str, link: str, app_name: str) -> Dict:
    """Subject, HTML and plain-text bodies for one ticket."""
    rows = email_rows(screen, record)
    ctx = dict(screen=screen, record=record, title=title or record.get("number"), track=track,
               track_emoji=track_emoji, sender=sender, note=(note or "").strip()[:2000], link=link,
               rows=rows, app_name=app_name, logo_src="cid:" + LOGO_CID,
               sent_at=timefmt.now_local().strftime("%d %b %Y, %I:%M %p"), tz=timefmt.label())
    html = render_template("email/ticket.html", **ctx)
    text = render_template("email/ticket.txt", **ctx)
    return {"subject": subject_for(screen, record, title, track), "html": html, "text": text, "ctx": ctx}


def send(cfg: dict, to: List[str], cc: List[str], subject: str, html: str, text: str,
         reply_to: str = "") -> None:
    """Send one message through the configured SMTP server. Raises MailError."""
    mail = cfg.get("mail") or {}
    if not enabled(cfg):
        raise MailError("Email is not set up yet: ask the administrator to fill the mail section of config.yaml.")
    if not to:
        raise MailError("Choose at least one person to send to.")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((mail.get("from_name") or "Pulse", mail["from_address"]))
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Message-ID"] = make_msgid(domain=mail["from_address"].split("@")[-1])
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    logo = os.path.join(os.path.dirname(__file__), "static", "img", "pulse-mark.png")
    if os.path.isfile(logo):
        with open(logo, "rb") as fh:
            msg.get_payload()[1].add_related(fh.read(), "image", "png", cid="<%s>" % LOGO_CID,
                                             filename="pulse.png", disposition="inline")
    timeout = int(mail.get("timeout_seconds") or 20)
    try:
        if mail.get("ssl"):
            server = smtplib.SMTP_SSL(mail["host"], int(mail.get("port") or 465), timeout=timeout,
                                      context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(mail["host"], int(mail.get("port") or 587), timeout=timeout)
        with server:
            if not mail.get("ssl") and mail.get("starttls", True):
                server.ehlo()
                if server.has_extn("starttls"):  # open relays often have no TLS: then send plain
                    server.starttls(context=ssl.create_default_context())
            if mail.get("username"):
                server.login(mail["username"], mail.get("password") or "")
            server.send_message(msg, to_addrs=list(dict.fromkeys(to + cc)))
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError("The mail server refused or could not be reached: %s" % exc) from exc

