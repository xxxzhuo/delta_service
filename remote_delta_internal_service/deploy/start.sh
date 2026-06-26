#!/usr/bin/env bash
set -euo pipefail

if [[ "${REPAIR_DEPLOY_MODE:-systemd}" != "docker" ]]; then
  cat >&2 <<'EOF'
Production deployment is systemd-first.

Use:
  bash deploy/start-systemd.sh

The legacy Docker path is still available only when explicitly requested:
  REPAIR_DEPLOY_MODE=docker bash deploy/start.sh
EOF
  exit 2
fi

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DEPLOY_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=source-env.sh
source "$DEPLOY_DIR/source-env.sh"
source "$DEPLOY_DIR/python-env.sh"
_deploy_source_env "$DEPLOY_DIR"
PYTHON_BIN="$(_deploy_pick_python "$ROOT_DIR")"

CONFIG_PATH="${APP_CONFIG_PATH:-$ROOT_DIR/deploy/config/app-config.yaml}"

if [[ ! -f "$CONFIG_PATH" ]]; then
  echo "配置文件不存在: $CONFIG_PATH" >&2
  exit 1
fi

if [[ ! -f "$DEPLOY_DIR/.env" ]]; then
  echo "错误: 缺少 deploy/.env。请执行: cp deploy/.env.example deploy/.env 并填写密钥。" >&2
  exit 1
fi

SERVICES_DIR="$(cd "$ROOT_DIR/.." && pwd)"
for sibling_repo in wecom-notify semantic-kernel-lite jdy-client; do
  if [[ ! -f "$SERVICES_DIR/$sibling_repo/pyproject.toml" ]]; then
    echo "错误: Docker 构建需要平行仓库 $SERVICES_DIR/$sibling_repo（独立 $sibling_repo 项目）。" >&2
    exit 1
  fi
done

bash "$ROOT_DIR/deploy/render.sh"
# The normal multi-service deployment is routed by the site gateway in
# `projects/web-design-/gateway`, which discovers this API container via Docker
# labels. The legacy Caddy proxy is kept behind the `standalone-proxy` profile
# for isolated Delta-only deployments and should not seize 80/443 by default.
docker compose -f "$ROOT_DIR/deploy/docker-compose.yml" up --build -d api worker

echo "检查语义模型 provider..."
docker compose -f "$ROOT_DIR/deploy/docker-compose.yml" exec -T api python - <<'PY'
from app.core.config_loader import load_settings
from semantic_kernel_lite.config import EmbeddingSettings, create_embedding_provider

settings = load_settings()
semantic = settings.delta_processor.semantic
provider = create_embedding_provider(
    EmbeddingSettings(
        provider=semantic.embedding_provider,
        model=semantic.embedding_model,
    )
)
print(f"semantic.embedding_provider={semantic.embedding_provider}")
print(f"semantic.embedding_model={semantic.embedding_model}")
print(f"semantic.provider_class={provider.__class__.__name__}")
PY

ENTRY_LINES="$(PYTHONPATH="$ROOT_DIR/backend" "$PYTHON_BIN" - <<'PY' "$CONFIG_PATH"
from pathlib import Path
import sys

from app.core.config_loader import load_raw_config_dict

config_path = Path(sys.argv[1]).resolve()
config = load_raw_config_dict(config_path)

server_config = config['server']
public_origin = server_config['public_origin']

def join_url(origin: str, path: str) -> str:
    normalized_path = '/' + path.lstrip('/')
    return origin.rstrip('/') + normalized_path

print(f"PUBLIC_ORIGIN={public_origin}")
print(f"OPS_URL={join_url(public_origin, server_config.get('ops_base_path', '/ops'))}/")
print(f"ENGINEER_URL={join_url(public_origin, server_config.get('engineer_base_path', '/engineer'))}/")
print(f"HEALTH_URL={join_url(public_origin, '/health')}")
api_base_path = server_config.get('api_base_path', '/api').rstrip('/')
print(f"RUNTIME_CONFIG_URL={join_url(public_origin, api_base_path + '/public/runtime-config')}")
print(f"PUBLIC_OPS_URL={join_url(public_origin, server_config.get('ops_base_path', '/ops'))}/")
print(f"PUBLIC_ENGINEER_URL={join_url(public_origin, server_config.get('engineer_base_path', '/engineer'))}/")
print(f"PUBLIC_HEALTH_URL={join_url(public_origin, '/health')}")
PY
)"

eval "$ENTRY_LINES"

echo "服务已启动。"
echo "浏览器直连管理端: $OPS_URL"
echo "浏览器直连工程师端: $ENGINEER_URL"
echo "浏览器直连健康检查: $HEALTH_URL"
echo "运行时配置: $RUNTIME_CONFIG_URL"
echo "配置的公共入口: $PUBLIC_ORIGIN"
echo "小程序/手机管理端: $PUBLIC_OPS_URL"
echo "小程序/手机工程师端: $PUBLIC_ENGINEER_URL"
echo "小程序/手机健康检查: $PUBLIC_HEALTH_URL"
