#!/usr/bin/env bash
set -euo pipefail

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
  echo "提示: 未找到 deploy/.env，请执行 cp deploy/.env.example deploy/.env 并填写 REPAIR_* 密钥。" >&2
fi

PYTHONPATH="$ROOT_DIR/backend" "$PYTHON_BIN" -c "
from pathlib import Path
import sys
from app.core.config_loader import load_raw_config_dict
from app.core.env_overrides import validate_required_secrets
path = Path(sys.argv[1])
validate_required_secrets(load_raw_config_dict(path))
" "$CONFIG_PATH"

"$PYTHON_BIN" "$ROOT_DIR/tools/render_runtime_config.py" "$CONFIG_PATH"
"$PYTHON_BIN" "$ROOT_DIR/tools/render_caddyfile.py" "$CONFIG_PATH"

echo "渲染完成。"
echo "如果要启动服务，请继续执行: bash deploy/start.sh"
