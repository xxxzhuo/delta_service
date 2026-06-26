#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SERVICE_NAME="${REPAIR_SERVICE_NAME:-repair-mvp-api}"
HEALTH_URL="${REPAIR_HEALTH_URL:-http://127.0.0.1:18080/health}"

cd "$ROOT_DIR"
bash "$ROOT_DIR/deploy/create-release.sh"

unit_file="/etc/systemd/system/${SERVICE_NAME}.service"
expected_workdir="${ROOT_DIR}/deploy/current/backend"
current_workdir="$(systemctl show "$SERVICE_NAME" -p WorkingDirectory --value 2>/dev/null || true)"

if [[ "$current_workdir" != "$expected_workdir" ]]; then
  cat >&2 <<EOF
systemd is not using the release symlink yet.

Current WorkingDirectory: ${current_workdir:-<unknown>}
Expected WorkingDirectory: $expected_workdir

Run once with sudo:
  sudo cp "$ROOT_DIR/deploy/systemd/repair-mvp-api.release.service" "$unit_file"
  sudo systemctl daemon-reload
  sudo systemctl restart "$SERVICE_NAME"

After that, this script can create releases and restart the service.
EOF
  exit 2
fi

if systemctl restart "$SERVICE_NAME" 2>/dev/null; then
  :
else
  old_pid="$(systemctl show "$SERVICE_NAME" -p MainPID --value)"
  if [[ -z "$old_pid" || "$old_pid" == "0" ]]; then
    echo "Cannot restart $SERVICE_NAME and no MainPID is available." >&2
    exit 1
  fi
  kill -KILL "$old_pid"
fi

for _ in $(seq 1 20); do
  sleep 1
  if curl -fsS "$HEALTH_URL" >/dev/null; then
    echo "Service healthy: $HEALTH_URL"
    systemctl show "$SERVICE_NAME" -p MainPID --value
    exit 0
  fi
done

echo "Service did not become healthy: $HEALTH_URL" >&2
systemctl status "$SERVICE_NAME" --no-pager -l || true
exit 1
