# Pulse

Operations and activity tracking portal: a metadata-driven Flask + MongoDB app
where a Super Admin configures each module's screens and fields from the UI.

**Status:** Phase 1. Sign-in, roles, config, the split-pane shell, the theme,
and Portal Management's menu builder and screen builder are in place. There are
no preset menus: a Super Admin builds every menu and screen from the UI.

## Stack

- Python 3.9, Flask 3.1 (Blueprints, Jinja2), Flask-Login, Flask-WTF (CSRF)
- MongoDB 5+ via PyMongo
- Gunicorn behind nginx for deployment
- Inter font vendored locally (no internet needed on servers)

## Layout

```
pulse/
  __init__.py      app factory (create_app)
  config.py        config.yaml loader + PULSE__SECTION__KEY env overrides
  db.py            MongoDB client and indexes
  rbac.py          roles (viewer < editor < super_admin) and @role_required
  users.py         user accounts, password hashing, bootstrap admin seeding
  menus.py         parent menus and sub menus (emoji, name, description, view)
  screens.py       screen definitions: tabs, fields, options
  records.py       records: validation, auto numbers, search, file storage
  cli.py           flask seed-example command
  auth/ account/ main/ admin/   blueprints
  templates/       Jinja2 templates (layout.html is the 15/85 shell)
  static/css/      tokens.css (theme tokens) and app.css
tests/             pytest suite (runs against mongomock, no server needed)
deploy/            gunicorn config and systemd unit
```

## Local development (macOS)

```bash
brew install python@3.9
brew tap mongodb/brew && brew install mongodb-community && brew services start mongodb-community

python3.9 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

cp config.example.yaml config.yaml   # edit secret_key and bootstrap_admin
flask --app wsgi run --debug --port 5001   # http://127.0.0.1:5001
pytest
```

macOS uses port 5000 for AirPlay Receiver, so use 5001 (or turn AirPlay
Receiver off in System Settings).

Sign in with the `bootstrap_admin` credentials from `config.yaml`. You will be
asked to set a new password on first sign-in.

## Configuration

All settings live in `config.yaml` (see `config.example.yaml`). Precedence:
built-in defaults < `config.yaml` < environment variables.

| Setting | Env override | Purpose |
|---|---|---|
| `app.secret_key` | `PULSE__APP__SECRET_KEY` | Signs session cookies. Required in production. |
| `app.session_cookie_secure` | `PULSE__APP__SESSION_COOKIE_SECURE` | `true` when served over HTTPS. |
| `mongo.uri` / `mongo.db_name` | `PULSE__MONGO__URI` / `PULSE__MONGO__DB_NAME` | Database connection. |
| `storage.upload_path` | `PULSE__STORAGE__UPLOAD_PATH` | Where attachments are stored. Created if missing. |
| `storage.max_upload_mb` | `PULSE__STORAGE__MAX_UPLOAD_MB` | Request size limit. |
| `bootstrap_admin.*` | `PULSE__BOOTSTRAP_ADMIN__PASSWORD` etc. | First Super Admin. |

Use `PULSE_CONFIG=/path/config.yaml` to load a file from elsewhere.

**Bootstrap Super Admin:** on startup, if no active Super Admin exists, the
configured account is created (or restored if it was disabled or demoted) and
must change its password at first sign-in. Once any Super Admin exists the
setting is ignored, so the bootstrap password in the file stops mattering.

## Building the portal (Super Admin)

1. **Portal Management → Screens & fields**: create a screen (e.g. *Incident*),
   add tabs, add fields to each tab, reorder them with the arrows, and toggle
   *Mandatory*, *Show in list* and *Searchable*. *Preview form* shows the result.
2. **Portal Management → Menus**: create a parent menu with an emoji, name and
   short description, then add sub menus. Each sub menu opens a screen's
   *Create form* or *List & search*, or a placeholder.
3. Field keys never change after creation. *Remove* hides a field but keeps its
   stored values; it can be restored. Retired dropdown options still display on
   old records.

4. **Portal Management → Users & access**: add users with a role and a
   temporary password (they must change it at first sign-in), change roles,
   disable accounts and reset passwords. The last active Super Admin can't be
   removed.

To see a worked example, run `flask --app wsgi seed-example`. It creates
🚨 Incident Management with Create Incident and List Incident, and an Incident
screen with five tabs. Nothing is created unless you run it.

To wipe test data, run `flask --app wsgi cleanup-data`. It deletes all menus,
screens, records, attachments and uploaded files, keeps users, and asks for
confirmation first (`--yes` skips the prompt). Use it only on test databases.

**Before go-live**, clear the test data but keep the set-up with
`sudo bash scripts/reset_for_prod.sh` on the server. It keeps users and their
permissions, menus, screens, fields, dropdown values, settings, email templates,
bulk upload templates and the Report builder layout; it deletes tickets, files,
comments, audit trail, notifications, bulk uploads and updates, exports, daily
report runs and Report builder reports (record numbers restart at 001). It stops
the `pulse` and `pulse-worker` services while it runs, writes a JSON backup of
everything it deletes to `/opt/pulse/backups/`, and asks before deleting
(`--yes` skips the question). It runs `flask --app wsgi reset-for-golive`.

Deleting a record from the list hides it everywhere but keeps it in the
database and its files on disk, for audit.

**Record numbers** follow `MM-YY-ACRONYM-NNNN`, e.g. `12-26-IM-0001`. MM and
YY are the creation month and year in GST; the acronym (2-3 letters) is set on
the parent menu (default: its initials); the running number is per acronym and
never resets. Records created before this format keep their old numbers.

**Comments**: every create and view form ends with a built-in Comments tab
(text plus one optional file). Editors and Super Admins can comment; each
comment is audited and notified, and shows in the PDF report.

**Exports**: every list view and the Audit Trail have *Export to Excel*, which
asks for a time frame (presets or custom GST dates) and applies the current
search and filters. The PDF download asks which tabs, comments and audit trail
to include. Tables page at 10/25/50/100 rows.

**Owners and My records**: every record has an owner, by default the person
who created it. Editors can change it from the Owner box at the top of the
form, and the change is audited. *My records* (sidebar, bottom, and the user
menu) lists everything you own across all menus, filtered by status and
created dates, with Excel export. Records from before owners existed belong to
their creator.

**Global search**: the search box left of the bell searches every record by
number and by every field, owner and comment. An exact record number opens
the record directly.

**Multi-select and table fields**: *Multi-select (checkboxes)* stores several
options; list filters match any of them. *Table (rows and columns)* uses the
field label as the table name; define columns with any field type except file
upload and record number. Forms start with one empty row; users add, edit and
delete rows, and empty rows are dropped on save. Any field can enable *Fit data
in table space*, so the list shows its full value (tables as a mini table) and
rows grow to fit.

**More field options**: *Multi-select dropdown* is a dropdown with tick boxes.
Table fields can be marked *Transpose* (column names down the left, each entry
as a column, with *+ Add entry*). File fields can *Allow multiple files*: users
add files over time and can remove individual ones; stored names get _1, _2, …

**User fields**: the *User (people in the portal)* input is a dropdown of
active users (also available as a table column). Searchable user fields become
list filters, and search matches the person's name or username.

**Menu access**: *Portal Management → Menu access* sets, for each user and
parent menu, No access, View only, View and edit, or By role (the default:
Viewers view, Editors edit). It covers the menu's sub menus, their records,
search, My records, the Audit Trail and notifications. Super Admins always have
full access. The same settings are on each user's edit page.

## Notifications and Audit Trail

Every create, edit and delete of a record is written to the `audit` collection
with the date, time, user and the fields that changed. Each entry is sent as a
notification to every other active user (bell, top right), grouped by record
number. Opening a notification, or the record itself, marks that record's
notifications as read; "Mark all as read" clears the rest. The Audit Trail
(sidebar, bottom) lists the full history, searchable by date range, user,
action and text. All times are stored in UTC and shown in Gulf Standard Time
(`app.timezone`, `app.timezone_label` in config.yaml).

## Roles

| Role | Access |
|---|---|
| Viewer | Read-only: lists and records; Create sub menus are hidden |
| Editor | Viewer plus create, edit and upload |
| Super Admin | Editor plus Portal Management |

Use `@role_required(EDITOR)` on any write route. Templates get `can_edit` and
`is_super_admin` to hide controls. Changing a password signs out the user's
other sessions.

## Deployment (RHEL 8.6 family)

Layout: app in `/opt/pulse/app` (code, `.venv`, `config.yaml`), uploads and exports in
`/opt/pulse/app/storage/`, user `pulse`, portal on port 6006. The full step-by-step guide
(online and offline install, upgrades, migration, recovery) is the technical documentation.

```bash
sudo dnf install -y python39 python39-pip rsync
# MongoDB: add the official repo, see https://www.mongodb.com/docs/manual/tutorial/install-mongodb-on-red-hat/
sudo useradd --system --home-dir /opt/pulse --shell /sbin/nologin pulse
sudo mkdir -p /opt/pulse/app && sudo tar -xzf pulse-release-<date>.tar.gz -C /opt/pulse/app --strip-components=1
cd /opt/pulse/app && sudo -u pulse python3.9 -m venv .venv && sudo -u pulse .venv/bin/pip install -r requirements.txt
sudo cp config.example.yaml config.yaml   # set secret_key, mongo, upload_path=/opt/pulse/app/storage/uploads
sudo chown -R pulse:pulse /opt/pulse && sudo chmod 640 config.yaml
sudo cp deploy/pulse.service deploy/pulse-worker.service deploy/pulse-backup.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now pulse pulse-worker pulse-backup
sudo firewall-cmd --permanent --add-port=6006/tcp && sudo firewall-cmd --reload
```

After upgrading from a version without the scale package, run once:
`sudo -u pulse PULSE_CONFIG=/opt/pulse/app/config.yaml .venv/bin/flask --app wsgi reindex-records`
(it stores search keys and status groups on existing tickets). See `docs/capacity.md`.

Gunicorn listens on `0.0.0.0:6006` (`PULSE_BIND` in `deploy/pulse.service`). For HTTPS, set it to
`127.0.0.1:6006` and put nginx in front; with SELinux enforcing: `sudo setsebool -P httpd_can_network_connect 1`.
Health check: `GET /healthz`.

## Theme

Pick the look with `app.theme` in `config.yaml`: `aurora` (light lavender, the default),
`sunrise` (warm peach) or `vivid` (indigo sidebar). A Super Admin can preview
any theme on a page by adding `?theme=sunrise` to the URL.


`pulse/static/css/tokens.css` maps the Stride theme (indigo `#533afd`, ink
`#0d253d`, Inter at weight 300, pill buttons, 8px spacing). Components use only
these variables, so retheming means editing that one file.
