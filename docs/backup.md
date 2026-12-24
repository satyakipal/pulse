# Backups and disaster recovery: set-up and checks

Nightly backups at 00:00 GST into `backup.path` in config.yaml (default `/home/pulse-system-backup`),
made by their own service, `pulse-backup` (separate from `pulse-worker`, which runs exports).
Paths below match the server: app in `/opt/pulse/app`, venv `.venv`, user `pulse`, port 6006.

## Set-up, step by step (as root)

1. **Get the new code and packages**

       cd /opt/pulse/app
       sudo -u pulse git pull
       sudo -u pulse .venv/bin/pip install -r requirements.txt

2. **Install the database tools and rsync** (mongodump makes a fast, exact copy; without it a
   slower JSON copy is made). RHEL 8 with the MongoDB repo already set up for mongod:

       dnf install -y mongodb-database-tools rsync
       mongodump --version

3. **Create the backup folder** (outside /opt and /root, so a bigger disk can be mounted there later)

       mkdir -p /home/pulse-system-backup
       chown pulse:pulse /home/pulse-system-backup
       chmod 750 /home/pulse-system-backup

   Optional, in config.yaml (only if the folder or tools are elsewhere):

       backup:
         path: /home/pulse-system-backup
         mongodump: ""        # e.g. /usr/bin/mongodump when not on PATH
         mongorestore: ""

4. **Install and start the backup service**

       cp deploy/pulse-backup.service /etc/systemd/system/
       systemctl daemon-reload
       systemctl enable --now pulse-backup
       systemctl restart pulse pulse-worker          # pick up the new code
       systemctl status pulse-backup --no-pager

5. **Set email and keep rules** in the portal: Portal Management › Backups › Settings.
   Tick the people (or type addresses), keep 3 years and daily database copies 60 days,
   and optionally an off-server copy folder. Email needs the `mail` section of config.yaml.

6. **Make the first backup and test it**

       sudo -u pulse env PULSE_CONFIG=/opt/pulse/app/config.yaml .venv/bin/flask --app wsgi backup run
       sudo -u pulse env PULSE_CONFIG=/opt/pulse/app/config.yaml .venv/bin/flask --app wsgi backup restore-test
       sudo bash scripts/restore.sh --dry-run /home/pulse-system-backup/daily/<name shown by backup run>

   (or press **Back up now** on the Backups › Status page).

7. **Check readiness**

       sudo bash scripts/check_ready.sh            # add --deep to re-check every checksum

   Fix every FAIL; WARN lines work but need a look. Run it again after any server change.

## What runs when

| Night (00:00 GST)            | Backups          | Excel covers (tickets created)  |
|------------------------------|------------------|---------------------------------|
| every night                  | daily            | the previous day                |
| Saturday 00:00 (Friday EOD)  | daily + weekly   | Saturday to Friday              |
| 1st of month (last day EOD)  | daily + monthly  | the month just ended            |
| Sunday                       | + restore test   | –                               |

Every backup holds a full database copy, structure JSON, Excel per ticket type, all documents
(hard-linked when unchanged) and config.yaml, plus manifest.json with checksums. Keep: 3 years;
daily database copies 60 days (weekly and monthly copies keep 3 years).

## Switching automatic backups off and on

Portal Management › Backups › Status has an **Automatic backups** switch (Super Admin only, on by
default). Off stops the daily, weekly and monthly backups; existing backups are kept, and Back up now
and `flask backup run` still work. While it is off, the Status page shows a red notice and System
health and `check-ready` report a failure. Switching it on after today's run time makes today's
backup straight away; nights missed while it was off are not made up.

## Recovery

See Portal Management › Backups › Recovery, or `RESTORE.md` in the backup folder.

    sudo bash scripts/restore.sh --dry-run <backup>
    sudo bash scripts/restore.sh <backup>                    # database + documents
    sudo bash scripts/restore.sh --files-only <backup>       # documents only
    sudo bash scripts/restore.sh --structure-only <backup>   # menus, screens, fields, users, settings
    flask --app wsgi backup import-excel /home/pulse-system-backup   # tickets from Excel
