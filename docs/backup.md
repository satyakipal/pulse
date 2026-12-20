# Backups and disaster recovery

Nightly backups at 00:00 GST into `backup.path` in config.yaml (default `/home/pulse-system-backup`),
made by their own service, `pulse-backup` (not the export worker).

## One-time set-up (root)

    pip install -r requirements.txt                      # inside /opt/pulse/app/.venv
    dnf install -y mongodb-database-tools rsync          # mongodump / mongorestore (else JSON copies are made)
    mkdir -p /home/pulse-system-backup
    chown pulse:pulse /home/pulse-system-backup && chmod 750 /home/pulse-system-backup
    cp deploy/pulse-backup.service /etc/systemd/system/
    systemctl daemon-reload && systemctl enable --now pulse-backup

Then Portal Management › Backups › Settings: email list, keep limits, optional off-server copy.
First check: `sudo -u pulse .venv/bin/flask --app wsgi backup run` (makes a backup now).

## What runs when

| Night (00:00 GST)            | Backups          | Excel covers (tickets created)  |
|------------------------------|------------------|---------------------------------|
| every night                  | daily            | the previous day                |
| Saturday 00:00 (Friday EOD)  | daily + weekly   | Saturday to Friday              |
| 1st of month (last day EOD)  | daily + monthly  | the month just ended            |
| Sunday                       | + restore test   | –                               |

Every backup holds a full database copy, structure JSON, Excel per ticket type, all documents
(hard-linked when unchanged) and config.yaml, plus manifest.json with checksums. Keep: 3 years;
daily database copies 60 days (weekly/monthly copies keep 3 years).

## Recovery

See Portal Management › Backups › Recovery, or `RESTORE.md` in the backup folder.

    sudo bash scripts/restore.sh --dry-run <backup>
    sudo bash scripts/restore.sh <backup>                    # database + documents
    sudo bash scripts/restore.sh --files-only <backup>       # documents only
    sudo bash scripts/restore.sh --structure-only <backup>   # menus, screens, fields, users, settings
    flask --app wsgi backup import-excel /home/pulse-system-backup   # tickets from Excel
