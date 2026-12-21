#!/usr/bin/env bash
# Pulse: check that the server is ready for production and can recover from a backup.
# Changes nothing. Exit code 0 = ready (maybe with warnings), 1 = something must be fixed.
#
# Usage (on the server, as root or with sudo):
#   sudo bash scripts/check_ready.sh          # services, port, app, database, storage, email, backups
#   sudo bash scripts/check_ready.sh --deep   # also re-check every checksum of the newest backup
#
# Settings (environment variables, defaults match the server set-up):
#   APP_DIR=/opt/pulse/app  PULSE_CONFIG=$APP_DIR/config.yaml  RUN_AS=pulse  PORT=6006
set -uo pipefail

APP_DIR="${APP_DIR:-/opt/pulse/app}"
PULSE_CONFIG="${PULSE_CONFIG:-$APP_DIR/config.yaml}"
RUN_AS="${RUN_AS:-pulse}"
PORT="${PORT:-6006}"
FLASK="$APP_DIR/.venv/bin/flask"
DEEP=""
[[ "${1:-}" == "--deep" ]] && DEEP="--deep"

fails=0
warns=0
ok()   { printf "  \033[32mPASS\033[0m  %-36s %s\n" "$1" "${2:-}"; }
warn() { printf "  \033[33mWARN\033[0m  %-36s %s\n" "$1" "${2:-}"; warns=$((warns+1)); }
bad()  { printf "  \033[31mFAIL\033[0m  %-36s %s\n" "$1" "${2:-}"; fails=$((fails+1)); }

echo
echo -e "\033[1mServer\033[0m"
id "$RUN_AS" >/dev/null 2>&1 && ok "User $RUN_AS" "exists" || bad "User $RUN_AS" "missing"
[[ -x "$FLASK" ]] && ok "App virtualenv" "$APP_DIR/.venv" || bad "App virtualenv" "$FLASK not found (set APP_DIR)"
if command -v systemctl >/dev/null 2>&1; then
  for svc in mongod pulse pulse-worker pulse-backup; do
    if ! systemctl cat "$svc" >/dev/null 2>&1; then
      bad "Service $svc" "not installed (copy deploy/$svc.service to /etc/systemd/system/)"
      continue
    fi
    active=$(systemctl is-active "$svc" 2>/dev/null); enabled=$(systemctl is-enabled "$svc" 2>/dev/null)
    if [[ "$active" == "active" && "$enabled" == "enabled" ]]; then ok "Service $svc" "running, starts at boot"
    elif [[ "$active" == "active" ]]; then warn "Service $svc" "running but not enabled: systemctl enable $svc"
    else bad "Service $svc" "$active: systemctl enable --now $svc"; fi
  done
else
  warn "systemd" "systemctl not found; services not checked"
fi
if command -v curl >/dev/null 2>&1; then
  code=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 "http://127.0.0.1:$PORT/login")
  [[ "$code" == "200" ]] && ok "Portal on port $PORT" "login page answers" || bad "Portal on port $PORT" "HTTP $code"
else
  warn "Portal on port $PORT" "curl not installed; not checked"
fi
for tool in mongodump mongorestore rsync; do
  command -v "$tool" >/dev/null 2>&1 && ok "Tool $tool" "$(command -v "$tool")" || warn "Tool $tool" "not on PATH"
done

[[ -x "$FLASK" ]] || { echo; echo "NOT READY: $fails failed."; exit 1; }
run() { if [[ "$(id -un)" == "$RUN_AS" ]]; then "$@"; else sudo -u "$RUN_AS" "$@"; fi; }
(cd "$APP_DIR" && run env PULSE_CONFIG="$PULSE_CONFIG" "$FLASK" --app wsgi check-ready $DEEP)
app_status=$?

echo
echo "Server checks: $fails failed, $warns warnings."
if [[ $fails -gt 0 || $app_status -ne 0 ]]; then
  echo "NOT READY: fix every FAIL above."
  exit 1
fi
echo "READY."
