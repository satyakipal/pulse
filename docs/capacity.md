# Capacity and limits

Target: about 200,000 tickets a year (1 million+ over 10 years), with attachments, and
10 people working at the same time.

## What keeps it fast

| Area | Rule |
|---|---|
| Dashboards | Default period **1 day**; Week, Month, Year; Custom at most **1 year**. Only tickets that are not closed are read into the page; period counts run in MongoDB (one indexed count per chart bar). Results are cached for 2 minutes per user and filter. |
| Text search | Lists, the top search box and the audit trail search text in tickets created in the **last 6 months**, unless a time frame (or a year) is picked. |
| ID search | A ticket number or reference ID (Ref ID, Reference Ticket Number, Associated Ticket Ref, Jira ID, Transaction Reference No…), typed in full or its start, is found in **every year** through the `keys` index. |
| Result cap | Any search (text and/or filters) shows at most **500** results (5 pages of 100) and then asks for more filters. Opening a list without search or filters pages through everything. |
| Ledger | Each parent menu has a ledger (list sub menu, set by the Super Admin on the menu). "Nothing found in the last 6 months" points users there to search older years. |
| Excel export | At most **1 year** per export (a calendar year can be picked). Up to 100 days downloads at once; longer runs in the background (`pulse-worker`) and appears under **My exports**, kept **7 days**. |
| Notifications | Read and unread are deleted by MongoDB **7 days** after they were made. |
| Sidebar | No ticket counts (they cost a full count on every page). |

## Values stored on each ticket

`keys` (upper-cased ticket number and ID field values), `sgroup` (open / progress / pending /
closed, from the Status option label), `closed_at`, `reopened_at`. They are set on every save.
Run `flask reindex-records` once after upgrading, and after renaming Status options in bulk or
adding an ID-like field to a screen that already has tickets. Saving the Status field in the
screen builder re-groups that screen's tickets automatically.

## Load test

`scripts/load_test.py` copies menus and screens into a separate database (`pulse_loadtest`),
creates 1,000,000 fake tickets over 10 years with your real dropdown values, and prints how
long each main page takes. It refuses to write to the portal's own database.

```bash
cd /opt/pulse
PULSE_CONFIG=/etc/pulse/config.yaml .venv/bin/python scripts/load_test.py --records 1000000
PULSE_CONFIG=/etc/pulse/config.yaml .venv/bin/python scripts/load_test.py --skip-generate   # timings again
PULSE_CONFIG=/etc/pulse/config.yaml .venv/bin/python scripts/load_test.py --drop            # remove it
```

## Server sizing (1M tickets)

- MongoDB data ~5–10 GB plus indexes: 16 GB RAM, SSD.
- Attachments: plan ~200 GB a year at ~1 MB per ticket, on a separate volume with backups.
- 4 gunicorn workers + 1 export worker.
