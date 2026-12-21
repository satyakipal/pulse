#!/usr/bin/env bash
# Pulse: restore from a backup made by the pulse-backup service.
#
# Usage (on the server, as root):
#   sudo bash scripts/restore.sh --dry-run <backup>          # check checksums, list steps; changes nothing
#   sudo bash scripts/restore.sh <backup>                    # case B: database + documents
#   sudo bash scripts/restore.sh --files-only <backup>       # case A: documents only
#   sudo bash scripts/restore.sh --structure-only <backup>   # case C: menus, screens, fields, users, settings
#
# <backup> is a folder such as /home/pulse-system-backup/daily/2026-12-20 (or weekly/2026-W51,
# monthly/2026-12). You are asked to type the backup's name to confirm. The current database is
# saved into <backup root>/pre-restore/ first. A backup whose checksums don't match its manifest
# is refused (add --force to restore it anyway).
#
# Settings (environment variables, defaults match the server set-up):
#   APP_DIR=/opt/pulse/app  PULSE_CONFIG=$APP_DIR/config.yaml  RUN_AS=pulse
#   SERVICES="pulse pulse-worker pulse-backup"
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/pulse/app}"
PULSE_CONFIG="${PULSE_CONFIG:-$APP_DIR/config.yaml}"
RUN_AS="${RUN_AS:-pulse}"
SERVICES="${SERVICES:-pulse pulse-worker pulse-backup}"
FLASK="$APP_DIR/.venv/bin/flask"
MODE=""
DRY=""
FORCE=""
BACKUP=""
for arg in "$@"; do
  case "$arg" in
    --dry-run|-n) DRY="--dry-run" ;;
    --files-only) MODE="--files-only" ;;
    --structure-only) MODE="--structure-only" ;;
    --force) FORCE="--force" ;;
    -*) echo "Unknown option: $arg"; exit 2 ;;
    *) BACKUP="$arg" ;;
  esac
done

[[ -n "$BACKUP" ]] || { sed -n '2,16p' "$0"; exit 2; }
BACKUP="$(cd "$BACKUP" 2>/dev/null && pwd)" || { echo "No such backup folder."; exit 1; }
[[ -f "$BACKUP/manifest.json" ]] || { echo "$BACKUP has no manifest.json: not a finished backup."; exit 1; }
[[ -x "$FLASK" ]] || { echo "Cannot find $FLASK (set APP_DIR)"; exit 1; }
[[ -f "$PULSE_CONFIG" ]] || { echo "Cannot find $PULSE_CONFIG (set PULSE_CONFIG; case A: copy it back from $BACKUP/app/config.yaml first)"; exit 1; }

run() {
  if [[ "$(id -un)" == "$RUN_AS" ]]; then "$@"; else sudo -u "$RUN_AS" "$@"; fi
}
flask_backup() {
  (cd "$APP_DIR" && run env PULSE_CONFIG="$PULSE_CONFIG" "$FLASK" --app wsgi backup restore "$@")
}

if [[ -n "$DRY" ]]; then
  flask_backup $MODE $FORCE --dry-run "$BACKUP"
  exit $?
fi

NAME="$(basename "$BACKUP")"
echo "Restore ${MODE:-database and documents} from $BACKUP"
read -r -p "Type the backup name ($NAME) to continue: " answer
[[ "$answer" == "$NAME" ]] || { echo "Cancelled; nothing changed."; exit 1; }

stopped=""
if command -v systemctl >/dev/null 2>&1 && [[ $EUID -eq 0 ]]; then
  echo "Stopping $SERVICES so nobody writes during the restore…"
  systemctl stop $SERVICES 2>/dev/null || true
  stopped="yes"
fi

status=0
flask_backup $MODE $FORCE --yes "$BACKUP" || status=$?

if [[ -n "$stopped" ]]; then
  echo "Starting $SERVICES…"
  systemctl start $SERVICES 2>/dev/null || true
fi
if [[ $status -ne 0 ]]; then
  echo "Restore FAILED (exit $status). The database saved before the restore is in the backup root, folder pre-restore/."
  exit $status
fi
echo "Restore finished. Sign in and check the newest tickets."
