#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

# Stop all MVP containers while keeping the persisted SQLite/uploads volumes.
docker compose -f "$ROOT_DIR/deploy/docker-compose.yml" down

echo "服务已关闭。"
echo "下次启动可执行: bash deploy/start.sh"
