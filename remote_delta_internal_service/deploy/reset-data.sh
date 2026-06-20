#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE_FILE="$ROOT_DIR/deploy/docker-compose.yml"

# Reset only the persisted business data for this project. We intentionally keep
# Caddy's state volumes so HTTPS certificates and proxy metadata do not need to
# be recreated after every demo-data cleanup.
docker compose -f "$COMPOSE_FILE" down

declare -a DATA_VOLUMES=(
  "deploy_repair_mvp_data"
  "delta_internal_service_repair_mvp_data"
)

removed_any=false
for volume_name in "${DATA_VOLUMES[@]}"; do
  if docker volume inspect "$volume_name" >/dev/null 2>&1; then
    docker volume rm "$volume_name"
    removed_any=true
  fi
done

if [[ "$removed_any" == false ]]; then
  echo "未发现可删除的业务数据卷，当前数据可能已经是空的。"
else
  echo "业务数据已清空。"
fi

echo "如需重新启动服务，请执行: bash deploy/start.sh"
