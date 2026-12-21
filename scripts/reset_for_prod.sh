#!/usr/bin/env bash
# Pulse: clear all test data and make the portal ready for production.
#
# KEPT:    users and their permissions (roles, menu access, dashboard access, tool access),
#          menus, screens, tabs, fields, field roles, dropdown values and their "Counts as",
#          settings (email templates, daily reporting set-up), bulk upload templates,
#          Report builder templates and layout, Ticket report templates.
# DELETED: tickets (records), record-number counters (numbering restarts at 001), uploaded
#          files (attachments, comment files, ticket report images), comments, audit trail,
#          notifications, bulk uploads and bulk updates, Excel exports, daily report runs,
#          Report builder reports and their history, Ticket reports.
#
# A backup is written first (BACKUP_DIR): every deleted collection as JSON, and the uploaded
# files as uploads.tar.gz.
#
# Usage (on the server, as root or with sudo):
#   sudo bash scripts/reset_for_prod.sh --dry-run  # only show what would be deleted and kept
#   sudo bash scripts/reset_for_prod.sh            # asks before deleting
#   sudo bash scripts/reset_for_prod.sh --yes      # no question
#
# Settings (environment variables, defaults match the server set-up):
#   APP_DIR=/opt/pulse/app  PULSE_CONFIG=$APP_DIR/config.yaml  RUN_AS=pulse
#   BACKUP_DIR=/opt/pulse/backups/before_golive_<date>
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/pulse/app}"
PULSE_CONFIG="${PULSE_CONFIG:-$APP_DIR/config.yaml}"
RUN_AS="${RUN_AS:-pulse}"
BACKUP_DIR="${BACKUP_DIR:-/opt/pulse/backups/before_golive_$(date +%Y%m%d_%H%M)}"
FLASK="$APP_DIR/.venv/bin/flask"
YES=""
DRY=""
for arg in "$@"; do
  case "$arg" in
    --yes|-y) YES="--yes" ;;
    --dry-run|-n) DRY="--dry-run" ;;
    *) echo "Unknown option: $arg (use --dry-run or --yes)"; exit 2 ;;
  esac
done

[[ -x "$FLASK" ]] || { echo "Cannot find $FLASK (set APP_DIR)"; exit 1; }
[[ -f "$PULSE_CONFIG" ]] || { echo "Cannot find $PULSE_CONFIG (set PULSE_CONFIG)"; exit 1; }

run() {
  if [[ "$(id -un)" == "$RUN_AS" ]]; then "$@"; else sudo -u "$RUN_AS" "$@"; fi
}

if [[ -n "$DRY" ]]; then
  cd "$APP_DIR"
  run env PULSE_CONFIG="$PULSE_CONFIG" "$FLASK" --app wsgi reset-for-golive --dry-run --backup-dir "$BACKUP_DIR"
  exit $?
fi

mkdir -p "$BACKUP_DIR"
chown "$RUN_AS" "$BACKUP_DIR" 2>/dev/null || true

stopped=""
if command -v systemctl >/dev/null 2>&1 && [[ $EUID -eq 0 ]]; then
  echo "Stopping pulse and pulse-worker so nobody writes while data is cleared…"
  systemctl stop pulse pulse-worker 2>/dev/null && stopped="yes" || true
fi

cd "$APP_DIR"
set +e
run env PULSE_CONFIG="$PULSE_CONFIG" "$FLASK" --app wsgi reset-for-golive --backup-dir "$BACKUP_DIR" $YES
status=$?
set -e

if [[ -n "$stopped" ]]; then
  echo "Starting pulse and pulse-worker again…"
  systemctl start pulse pulse-worker
fi
[[ $status -eq 0 ]] && echo "Backup of the deleted data: $BACKUP_DIR"
[[ $status -eq 0 ]] && echo "Next: sign in, check the menus, then ask everyone to refresh their browser."
exit $status
