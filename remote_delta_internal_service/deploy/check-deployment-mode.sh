#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SERVICE_NAME="${REPAIR_SERVICE_NAME:-repair-mvp-api}"
EXPECTED_WORKDIR="$ROOT_DIR/deploy/current/backend"
HEALTH_URL="${REPAIR_HEALTH_URL:-http://127.0.0.1:18080/health}"
status=0

echo "service=$SERVICE_NAME"
echo "expected_mode=systemd"
echo "expected_workdir=$EXPECTED_WORKDIR"
echo "current_release=$(readlink "$ROOT_DIR/deploy/current" 2>/dev/null || true)"
echo "service_active=$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || true)"
echo "service_main_pid=$(systemctl show "$SERVICE_NAME" -p MainPID --value 2>/dev/null || true)"
service_workdir="$(systemctl show "$SERVICE_NAME" -p WorkingDirectory --value 2>/dev/null || true)"
echo "service_workdir=$service_workdir"
if [[ "$service_workdir" == "$EXPECTED_WORKDIR" ]]; then
  echo "release_symlink_active=yes"
else
  echo "release_symlink_active=no"
  status=2
fi

if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
  echo "health=ok"
else
  echo "health=failed"
  status=3
fi

if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -Eq 'repair|delta|mvp'; then
  echo "docker_runtime=unexpected_active"
  status=4
else
  echo "docker_runtime=not_active"
fi

exit "$status"
