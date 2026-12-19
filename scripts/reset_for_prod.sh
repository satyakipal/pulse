#!/usr/bin/env bash
# Pulse: clear all test data and make the portal ready for production.
#
# KEPT:    users and their permissions (roles, menu access, dashboard access, tool access),
#          menus, screens, tabs, fields, dropdown values, settings (email templates, daily
#          reporting), bulk upload templates, the Report builder layout.
# DELETED: tickets (records), record-number counters (numbering restarts at 001), uploaded
#          files, comments, audit trail, notifications, bulk uploads and bulk updates, Excel
#          exports, daily report runs, Report builder reports and their history.
#
# A JSON backup of everything deleted is written first (BACKUP_DIR).
#
# Usage (on the server, as root or with sudo):
#   sudo bash scripts/reset_for_prod.sh          # asks before deleting
#   sudo bash scripts/reset_for_prod.sh --yes    # no question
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
[[ "${1:-}" == "--yes" || "${1:-}" == "-y" ]] && YES="--yes"

[[ -x "$FLASK" ]] || { echo "Cannot find $FLASK (set APP_DIR)"; exit 1; }
[[ -f "$PULSE_CONFIG" ]] || { echo "Cannot find $PULSE_CONFIG (set PULSE_CONFIG)"; exit 1; }

run() {
  if [[ "$(id -un)" == "$RUN_AS" ]]; then "$@"; else sudo -u "$RUN_AS" "$@"; fi
}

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
exit $status
