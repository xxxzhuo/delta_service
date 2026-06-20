#!/usr/bin/env bash
set -euo pipefail

# Local Python runner for the Delta internal service.
#
# This script is intentionally separate from the Docker Compose scripts. It is
# for fast browser/API debugging on one machine: stop any API process started by
# this script, optionally remove local SQLite/uploads state, and start Uvicorn
# with the same APP_CONFIG_PATH/deploy/.env configuration model as production.

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DEPLOY_DIR="$ROOT_DIR/deploy"
GENERATED_DIR="$DEPLOY_DIR/.generated"
PID_FILE="$GENERATED_DIR/local-dev.pid"
LOG_FILE="$GENERATED_DIR/local-dev.log"
DEFAULT_CONFIG_PATH="$ROOT_DIR/deploy/config/app-config.yaml"
CONFIG_PATH="${APP_CONFIG_PATH:-$DEFAULT_CONFIG_PATH}"
HOST="127.0.0.1"
PORT=""
FOREGROUND=false
CLEAN=false
DELTA_FIXTURES=false
COMMAND="${1:-restart}"

if [[ "$COMMAND" == "-h" || "$COMMAND" == "--help" ]]; then
  COMMAND="help"
fi

if [[ $# -gt 0 ]]; then
  shift
fi

usage() {
  cat <<EOF
Usage:
  bash deploy/local-dev.sh [start|stop|restart|status|clean] [options]

Options:
  --clean              Remove local SQLite/uploads state before start/restart.
  --config PATH        Use a specific app-config YAML. Also exported as APP_CONFIG_PATH.
  --host HOST          Bind host. Default: 127.0.0.1.
  --port PORT          Bind port. Default: server.backend_port from config, fallback 18080.
  --foreground         Run Uvicorn in the foreground instead of writing a PID/log file.
  --delta-fixtures     Enable real Delta mode using the repo's statement_1 Excel inputs.
  -h, --help           Show this help.

Environment:
  PYTHON_BIN           Python executable. Default: active VIRTUAL_ENV, .venv, python3.13, python3.
  APP_CONFIG_PATH      Alternative way to set --config.
  LOCAL_DEV_PLACEHOLDER_SECRETS=0
                       Disable automatic local placeholder secrets when deploy/.env is absent.

Examples:
  bash deploy/local-dev.sh restart
  bash deploy/local-dev.sh restart --clean
  APP_CONFIG_PATH=/tmp/delta.yaml bash deploy/local-dev.sh restart --port 18180
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --clean)
      CLEAN=true
      shift
      ;;
    --config)
      CONFIG_PATH="$2"
      shift 2
      ;;
    --host)
      HOST="$2"
      shift 2
      ;;
    --port)
      PORT="$2"
      shift 2
      ;;
    --foreground)
      FOREGROUND=true
      shift
      ;;
    --delta-fixtures)
      DELTA_FIXTURES=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "未知参数: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

mkdir -p "$GENERATED_DIR"

# shellcheck source=source-env.sh
source "$DEPLOY_DIR/source-env.sh"
ENV_FILE_EXISTS=false
[[ -f "$DEPLOY_DIR/.env" ]] && ENV_FILE_EXISTS=true
_deploy_source_env "$DEPLOY_DIR"

if [[ ! -f "$CONFIG_PATH" ]]; then
  echo "配置文件不存在: $CONFIG_PATH" >&2
  exit 1
fi

PYTHON_BIN="${PYTHON_BIN:-}"
python_has_module() {
  local python_bin="$1"
  local module_name="$2"
  "$python_bin" - "$module_name" >/dev/null 2>&1 <<'PY'
import importlib.util
import sys

raise SystemExit(0 if importlib.util.find_spec(sys.argv[1]) else 1)
PY
}

python_supported() {
  local python_bin="$1"
  "$python_bin" - >/dev/null 2>&1 <<'PY'
import sys

raise SystemExit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)
PY
}

python_version_label() {
  local python_bin="$1"
  "$python_bin" - <<'PY'
import sys

print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
PY
}

if [[ -z "$PYTHON_BIN" ]]; then
  declare -a PYTHON_CANDIDATES=()
  [[ -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/python" ]] && PYTHON_CANDIDATES+=("$VIRTUAL_ENV/bin/python")
  [[ -x "$ROOT_DIR/.venv/bin/python" ]] && PYTHON_CANDIDATES+=("$ROOT_DIR/.venv/bin/python")
  command -v python3.13 >/dev/null 2>&1 && PYTHON_CANDIDATES+=("$(command -v python3.13)")
  command -v python3.12 >/dev/null 2>&1 && PYTHON_CANDIDATES+=("$(command -v python3.12)")
  command -v python3 >/dev/null 2>&1 && PYTHON_CANDIDATES+=("$(command -v python3)")
  for candidate in "${PYTHON_CANDIDATES[@]}"; do
    if python_supported "$candidate"; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
  PYTHON_BIN="${PYTHON_BIN:-python3}"
elif ! python_supported "$PYTHON_BIN"; then
  echo "Python 版本不受当前依赖支持: $PYTHON_BIN ($(python_version_label "$PYTHON_BIN"))" >&2
  echo "请使用 Python 3.10-3.13，推荐 Python 3.13；例如: PYTHON_BIN=/opt/homebrew/bin/python3.13 bash deploy/local-dev.sh restart" >&2
  exit 1
fi

PYTHONPATH_VALUE="$ROOT_DIR/backend:$ROOT_DIR/../wecom-notify/src:$ROOT_DIR/../semantic-kernel-lite/src:$ROOT_DIR/../jdy-client/src${PYTHONPATH:+:$PYTHONPATH}"

config_value() {
  local key_path="$1"
  "$PYTHON_BIN" - "$CONFIG_PATH" "$key_path" <<'PY'
from pathlib import Path
import sys

config_path = Path(sys.argv[1])
section, key = sys.argv[2].split(".", 1)
current = None
for raw_line in config_path.read_text(encoding="utf-8").splitlines():
    line = raw_line.split("#", 1)[0].rstrip()
    if not line.strip():
        continue
    if not raw_line.startswith((" ", "\t")) and line.endswith(":"):
        current = line[:-1].strip()
        continue
    if current == section and raw_line.startswith("  "):
        stripped = line.strip()
        if stripped.startswith(f"{key}:"):
            value = stripped.split(":", 1)[1].strip().strip('"').strip("'")
            print(value)
            break
PY
}

local_url() {
  local path="${1:-/}"
  if [[ "$path" != /* ]]; then
    path="/$path"
  fi
  path="${path%/}"
  if [[ -z "$path" ]]; then
    path="/"
  fi
  if [[ "$path" == "/" ]]; then
    echo "http://$HOST:$PORT/"
  else
    echo "http://$HOST:$PORT$path/"
  fi
}

if [[ -z "$PORT" ]]; then
  PORT="$(config_value "server.backend_port")"
  PORT="${PORT:-18080}"
fi

if [[ "$ENV_FILE_EXISTS" == false && "${LOCAL_DEV_PLACEHOLDER_SECRETS:-1}" != "0" ]]; then
  # Docker/production startup still requires deploy/.env. The local Python
  # runner is intentionally lighter: when .env is absent, provide non-secret
  # placeholders and force mock notifications so developers can boot the app
  # without configuring WeChat/ServerChan credentials.
  export DELTAEV_PUBLIC_ORIGIN="${DELTAEV_PUBLIC_ORIGIN:-http://localhost:$PORT}"
  export REPAIR_JWT_SECRET="${REPAIR_JWT_SECRET:-local-dev-jwt-secret}"
  export REPAIR_WECHAT_APP_ID="${REPAIR_WECHAT_APP_ID:-wx-local-dev}"
  export REPAIR_WECHAT_APP_SECRET="${REPAIR_WECHAT_APP_SECRET:-local-dev-wechat-secret}"
  export REPAIR_NOTIFICATIONS_PROVIDER="${REPAIR_NOTIFICATIONS_PROVIDER:-mock}"
fi

if [[ "$DELTA_FIXTURES" == true ]]; then
  DELTA_FIXTURE_DIR="$(cd "$ROOT_DIR/../.." && pwd)/meta-workflow-creator/cases/customer_support_Delta/inputs"
  if [[ ! -d "$DELTA_FIXTURE_DIR" ]]; then
    echo "Delta fixture 数据目录不存在: $DELTA_FIXTURE_DIR" >&2
    exit 1
  fi
  export REPAIR_DELTA_ENABLED=true
  export REPAIR_DELTA_MODE=delta
  export REPAIR_DELTA_REFERENCE_DATA_DIR="$DELTA_FIXTURE_DIR"
fi

is_running() {
  local pid="$1"
  [[ -n "$pid" ]] && kill -0 "$pid" >/dev/null 2>&1
}

health_ok() {
  "$PYTHON_BIN" - "$HOST" "$PORT" >/dev/null 2>&1 <<'PY'
import sys
import urllib.request

host, port = sys.argv[1], sys.argv[2]
try:
    with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=0.5) as response:
        raise SystemExit(0 if response.status == 200 else 1)
except Exception:
    raise SystemExit(1)
PY
}

stop_service() {
  if [[ ! -f "$PID_FILE" ]]; then
    echo "未找到本地服务 PID 文件。"
    return 0
  fi

  local pid
  pid="$(cat "$PID_FILE")"
  if is_running "$pid"; then
    echo "停止本地服务进程: $pid"
    kill "$pid"
    for _ in {1..20}; do
      if ! is_running "$pid"; then
        break
      fi
      sleep 0.2
    done
    if is_running "$pid"; then
      echo "进程未正常退出，强制停止: $pid"
      kill -9 "$pid"
    fi
  else
    echo "PID 文件中的进程已不存在: $pid"
  fi
  rm -f "$PID_FILE"
}

clean_data() {
  echo "清理本地业务数据..."
  "$PYTHON_BIN" - "$CONFIG_PATH" "$ROOT_DIR" <<'PY'
from pathlib import Path
import shutil
import sys

config_path = Path(sys.argv[1]).resolve()
root_dir = Path(sys.argv[2]).resolve()

def top_level_value(section: str, key: str) -> str:
    current = None
    for raw_line in config_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not raw_line.startswith((" ", "\t")) and line.endswith(":"):
            current = line[:-1].strip()
            continue
        if current == section and raw_line.startswith("  "):
            stripped = line.strip()
            if stripped.startswith(f"{key}:"):
                return stripped.split(":", 1)[1].strip().strip('"').strip("'")
    return ""

def sqlite_path(url: str) -> Path | None:
    if not url.startswith("sqlite:///"):
        return None
    raw = url.removeprefix("sqlite:///")
    if not raw:
        return None
    path = Path(raw)
    return path if path.is_absolute() else root_dir / path

targets: list[Path] = []
db_path = sqlite_path(top_level_value("database", "url"))
if db_path:
    targets.extend([db_path, Path(str(db_path) + "-journal"), Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")])

upload_dir = top_level_value("storage", "upload_dir").strip()
if upload_dir:
    path = Path(upload_dir)
    targets.append(path if path.is_absolute() else root_dir / path)

removed = False
for target in targets:
    if target.is_dir():
        shutil.rmtree(target)
        print(f"removed directory: {target}")
        removed = True
    elif target.exists():
        target.unlink()
        print(f"removed file: {target}")
        removed = True

if not removed:
    print("no local SQLite/upload data found")
PY
}

start_service() {
  if ! python_has_module "$PYTHON_BIN" "uvicorn"; then
    echo "Python 环境缺少 uvicorn: $PYTHON_BIN" >&2
    echo "请先安装依赖，或用 PYTHON_BIN=/path/to/python 指向已安装依赖的环境。" >&2
    echo "示例: cd backend && $PYTHON_BIN -m pip install -r requirements-base.txt" >&2
    exit 1
  fi

  if [[ -f "$PID_FILE" ]]; then
    local existing_pid
    existing_pid="$(cat "$PID_FILE")"
    if is_running "$existing_pid"; then
      echo "本地服务已在运行: $existing_pid"
      echo "URL: http://$HOST:$PORT"
      exit 0
    fi
    rm -f "$PID_FILE"
  fi

  echo "启动本地服务..."
  echo "配置: $CONFIG_PATH"
  echo "Python: $PYTHON_BIN"
  echo "URL: http://$HOST:$PORT"
  echo "日志: $LOG_FILE"

  if [[ "$FOREGROUND" == true ]]; then
    cd "$ROOT_DIR"
    APP_CONFIG_PATH="$CONFIG_PATH" PYTHONPATH="$PYTHONPATH_VALUE" \
      "$PYTHON_BIN" -m uvicorn app.main:create_app --factory --host "$HOST" --port "$PORT"
    return
  fi

  (
    cd "$ROOT_DIR"
    APP_CONFIG_PATH="$CONFIG_PATH" PYTHONPATH="$PYTHONPATH_VALUE" \
      nohup "$PYTHON_BIN" -m uvicorn app.main:create_app --factory --host "$HOST" --port "$PORT" \
      >"$LOG_FILE" 2>&1 &
    echo $! >"$PID_FILE"
  )

  local pid
  pid="$(cat "$PID_FILE")"
  for _ in {1..30}; do
    if is_running "$pid" && health_ok; then
      break
    fi
    sleep 0.2
  done
  if ! is_running "$pid" || ! health_ok; then
    echo "本地服务启动失败，最近日志如下:" >&2
    tail -n 80 "$LOG_FILE" >&2 || true
    rm -f "$PID_FILE"
    exit 1
  fi
  echo "本地服务已启动: pid=$pid"
  echo "健康检查: http://$HOST:$PORT/health"
  echo "调度台: $(local_url "$(config_value "server.ops_base_path")")"
  echo "管理台: $(local_url "$(config_value "server.admin_base_path")")"
  echo "工程师端: $(local_url "$(config_value "server.engineer_base_path")")"
  echo "客户入口: $(local_url "$(config_value "server.customer_base_path")")"
}

status_service() {
  if [[ -f "$PID_FILE" ]]; then
    local pid
    pid="$(cat "$PID_FILE")"
    if is_running "$pid"; then
      echo "本地服务运行中: pid=$pid"
      echo "URL: http://$HOST:$PORT"
      echo "日志: $LOG_FILE"
      exit 0
    fi
  fi
  echo "本地服务未运行。"
}

case "$COMMAND" in
  start)
    [[ "$CLEAN" == true ]] && clean_data
    start_service
    ;;
  stop)
    stop_service
    ;;
  restart)
    stop_service
    [[ "$CLEAN" == true ]] && clean_data
    start_service
    ;;
  status)
    status_service
    ;;
  clean)
    stop_service
    clean_data
    ;;
  help)
    usage
    ;;
  *)
    echo "未知命令: $COMMAND" >&2
    usage >&2
    exit 1
    ;;
esac
