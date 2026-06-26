#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="${ROOT_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
SERVICE_NAME="${REPAIR_SERVICE_NAME:-repair-mvp-api}"
HEALTH_URL="${REPAIR_HEALTH_URL:-http://127.0.0.1:18080/health}"
PUBLIC_HEALTH_URL="${REPAIR_PUBLIC_HEALTH_URL:-https://www.deltaev.cn/health}"
PYTHON_BIN="${REPAIR_PYTHON_BIN:-/mnt/data/services/.venvs/repair-mvp/bin/python}"
CONFIG_PATH="${APP_CONFIG_PATH:-$ROOT_DIR/deploy/current/deploy/config/app-config.host.yaml}"
DB_PATH="${REPAIR_DB_PATH:-$ROOT_DIR/.local/runtime/repair_mvp.db}"
ENV_FILE="${REPAIR_ENV_FILE:-$ROOT_DIR/deploy/current/deploy/.env}"

failures=0
warnings=0

pass() {
  printf 'PASS %s\n' "$1"
}

fail() {
  printf 'FAIL %s\n' "$1"
  failures=$((failures + 1))
}

warn() {
  printf 'WARN %s\n' "$1"
  warnings=$((warnings + 1))
}

metric() {
  printf 'INFO %s=%s\n' "$1" "$2"
}

check_equals() {
  local name="$1"
  local actual="$2"
  local expected="$3"
  if [[ "$actual" == "$expected" ]]; then
    pass "$name"
  else
    fail "$name expected=$expected actual=${actual:-<empty>}"
  fi
}

echo "hardening_audit_started=$(TZ=Asia/Shanghai date --iso-8601=seconds)"
metric root_dir "$ROOT_DIR"
metric config_path "$CONFIG_PATH"
metric db_path "$DB_PATH"
metric env_file "$ENV_FILE"

if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE"
  set +a
else
  warn "env_file_not_found path=$ENV_FILE"
fi

expected_workdir="$ROOT_DIR/deploy/current/backend"
service_active="$(systemctl is-active "$SERVICE_NAME" 2>/dev/null || true)"
service_pid="$(systemctl show "$SERVICE_NAME" -p MainPID --value 2>/dev/null || true)"
service_workdir="$(systemctl show "$SERVICE_NAME" -p WorkingDirectory --value 2>/dev/null || true)"
current_release="$(readlink -f "$ROOT_DIR/deploy/current" 2>/dev/null || true)"

metric service "$SERVICE_NAME"
metric service_pid "$service_pid"
metric service_workdir "$service_workdir"
metric current_release "$current_release"
check_equals systemd_active "$service_active" active
check_equals systemd_uses_release_symlink "$service_workdir" "$expected_workdir"

if [[ -n "$current_release" && -d "$current_release" && -f "$current_release/VERSION" ]]; then
  pass release_version_file_present
else
  fail "release_version_file_present current_release=$current_release"
fi

if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' 2>/dev/null | grep -Eq 'repair|delta|mvp'; then
  fail docker_runtime_not_active
else
  pass docker_runtime_not_active
fi

if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
  pass local_health_ok
else
  fail "local_health_ok url=$HEALTH_URL"
fi

if curl -fsS "$PUBLIC_HEALTH_URL" >/dev/null 2>&1; then
  pass public_health_ok
else
  warn "public_health_unreachable url=$PUBLIC_HEALTH_URL"
fi

if [[ -f /etc/caddy/Caddyfile ]]; then
  if sudo grep -q "$ROOT_DIR/deploy/current/ops-web" /etc/caddy/Caddyfile \
    && sudo grep -q "$ROOT_DIR/deploy/current/customer-web" /etc/caddy/Caddyfile; then
    pass caddy_static_roots_use_release
  else
    fail caddy_static_roots_use_release
  fi
  if sudo grep -q 'request_body' /etc/caddy/Caddyfile && sudo grep -q 'read_timeout 30s' /etc/caddy/Caddyfile; then
    pass caddy_standard_request_protection
  else
    warn caddy_standard_request_protection_missing
  fi
  if command -v caddy >/dev/null 2>&1 && caddy list-modules 2>/dev/null | grep -qi 'rate.*limit'; then
    pass caddy_rate_limit_module_available
  else
    warn caddy_rate_limit_module_absent_operator_deferred_api_rate_limit_active
  fi
else
  warn caddyfile_not_found
fi

bak_count="$("$PYTHON_BIN" - "$ROOT_DIR" <<'PY'
from pathlib import Path
import sys

root = Path(sys.argv[1])
count = 0
for base in ['backend', 'ops-web', 'customer-web', 'deploy/current', 'tools']:
    path = root / base
    if not path.exists():
        continue
    for item in path.rglob('*'):
        if not item.is_file():
            continue
        name = item.name
        if name.endswith(('~', '.bak', '.tmp', '.orig')) or '.bak-' in name or name.endswith('.bak-'):
            count += 1
print(count)
PY
)"
metric bak_file_count "$bak_count"
check_equals bak_files_absent "$bak_count" 0

while IFS= read -r line; do
  case "$line" in
    PASS*) pass "${line#PASS }" ;;
    FAIL*) fail "${line#FAIL }" ;;
    WARN*) warn "${line#WARN }" ;;
    INFO*) echo "$line" ;;
    *) echo "$line" ;;
  esac
done < <(APP_CONFIG_PATH="$CONFIG_PATH" PYTHONPATH="$ROOT_DIR/deploy/current/backend" "$PYTHON_BIN" - "$DB_PATH" 2>/tmp/audit-hardening-python.err <<'PY'
from __future__ import annotations

import csv
import sqlite3
import sys
from pathlib import Path

from app.core.config import get_settings

db_path = sys.argv[1]
settings = get_settings()

def emit(status: str, name: str, detail: str = '') -> None:
    print(f'{status} {name}{(" " + detail) if detail else ""}')

if settings.business_data.provider == 'csv':
    csv_dir = Path(settings.business_data.dir)

    def read_rows(name: str) -> tuple[list[str], list[dict[str, str]]]:
        path = csv_dir / f'{name}.csv'
        if not path.exists():
            return [], []
        with path.open('r', encoding='utf-8-sig', newline='') as handle:
            reader = csv.DictReader(handle)
            return list(reader.fieldnames or []), list(reader)

    outbox_schema, outbox_rows = read_rows('notification_outbox')
    emit('PASS' if outbox_schema else 'FAIL', 'notification_outbox_table_present')
    failed = sum(1 for row in outbox_rows if row.get('status') == 'FAILED')
    pending_without_schedule = sum(
        1
        for row in outbox_rows
        if row.get('status') == 'PENDING' and not (row.get('next_attempt_at') or '').strip()
    )
    emit('PASS' if failed == 0 else 'FAIL', 'notification_outbox_no_failed', f'count={failed}')
    emit('PASS' if pending_without_schedule == 0 else 'FAIL', 'notification_pending_has_schedule', f'count={pending_without_schedule}')

    log_schema, _log_rows = read_rows('notification_logs')
    emit('PASS' if {'response_payload', 'status'}.issubset(log_schema) else 'FAIL', 'notification_logs_response_payload_present')

    _wo_schema, work_orders = read_rows('work_orders')
    _sched_schema, schedule_rows = read_rows('schedule_assignments')
    _map_schema, map_rows = read_rows('engineer_identity_map')
    empty_wo = sum(1 for row in work_orders if row.get('status') == 'DISPATCHED' and not (row.get('engineer_wecom_userid') or '').strip())
    empty_sched = sum(
        1
        for row in schedule_rows
        if row.get('status') in {'DISPATCHED', 'ASSIGNED'} and not (row.get('engineer_userid') or '').strip()
    )
    maps = sum(1 for row in map_rows if row.get('active') in {'1', 'true', 'True'} and (row.get('wecom_userid') or '').strip())
    emit('PASS' if maps > 0 or not work_orders else 'FAIL', 'engineer_identity_active_mappings', f'count={maps}')
    emit('PASS' if empty_wo == 0 else 'FAIL', 'dispatched_work_orders_have_wecom_userid', f'count={empty_wo}')
    emit('PASS' if empty_sched == 0 else 'FAIL', 'schedule_assignments_have_engineer_userid', f'count={empty_sched}')

    _job_schema, jobs = read_rows('async_jobs')
    async_failed = sum(1 for row in jobs if row.get('status') == 'FAILED')
    async_pending_no_schedule = sum(
        1
        for row in jobs
        if row.get('status') == 'PENDING' and not (row.get('scheduled_at') or '').strip()
    )
    emit('PASS' if async_failed == 0 else 'FAIL', 'async_jobs_no_failed', f'count={async_failed}')
    emit('PASS' if async_pending_no_schedule == 0 else 'FAIL', 'async_pending_has_schedule', f'count={async_pending_no_schedule}')
else:
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    def scalar(sql: str):
        return cur.execute(sql).fetchone()[0]

    outbox_exists = scalar("select count(*) from sqlite_master where type='table' and name='notification_outbox'")
    emit('PASS' if outbox_exists else 'FAIL', 'notification_outbox_table_present')
    if outbox_exists:
        failed = scalar("select count(*) from notification_outbox where status='FAILED'")
        pending_without_schedule = scalar("select count(*) from notification_outbox where status='PENDING' and (next_attempt_at is null or trim(next_attempt_at)='')")
        emit('PASS' if failed == 0 else 'FAIL', 'notification_outbox_no_failed', f'count={failed}')
        emit('PASS' if pending_without_schedule == 0 else 'FAIL', 'notification_pending_has_schedule', f'count={pending_without_schedule}')

    log_schema = [row[1] for row in cur.execute('pragma table_info(notification_logs)')]
    emit('PASS' if {'response_payload', 'status'}.issubset(log_schema) else 'FAIL', 'notification_logs_response_payload_present')

    empty_wo = scalar("select count(*) from work_orders where status='DISPATCHED' and (engineer_wecom_userid is null or trim(engineer_wecom_userid)='')")
    empty_sched = scalar("select count(*) from schedule_assignments where status in ('DISPATCHED','ASSIGNED') and (engineer_userid is null or trim(engineer_userid)='')")
    maps = scalar("select count(*) from engineer_identity_map where active=1 and trim(wecom_userid)<>''")
    emit('PASS' if maps > 0 else 'FAIL', 'engineer_identity_active_mappings', f'count={maps}')
    emit('PASS' if empty_wo == 0 else 'FAIL', 'dispatched_work_orders_have_wecom_userid', f'count={empty_wo}')
    emit('PASS' if empty_sched == 0 else 'FAIL', 'schedule_assignments_have_engineer_userid', f'count={empty_sched}')

    async_failed = scalar("select count(*) from async_jobs where status='FAILED'")
    async_pending_no_schedule = scalar("select count(*) from async_jobs where status='PENDING' and (scheduled_at is null or trim(scheduled_at)='')")
    emit('PASS' if async_failed == 0 else 'FAIL', 'async_jobs_no_failed', f'count={async_failed}')
    emit('PASS' if async_pending_no_schedule == 0 else 'FAIL', 'async_pending_has_schedule', f'count={async_pending_no_schedule}')
    conn.close()

emit('PASS' if settings.worker.mode in {'embedded', 'external'} else 'FAIL', 'worker_auto_mode', f'mode={settings.worker.mode}')
emit('PASS' if settings.notifications.work_order_provider == 'wecom' else 'FAIL', 'work_order_notifications_use_wecom', f'provider={settings.notifications.work_order_provider or settings.notifications.provider}')
emit('PASS' if settings.wecom.corp_id and settings.wecom.agent_id and settings.wecom.agent_secret else 'FAIL', 'wecom_app_credentials_present')
emit('PASS' if settings.api_protection.enable_rate_limit else 'FAIL', 'api_rate_limit_enabled')
emit('PASS' if settings.api_protection.timeout_seconds > 0 else 'FAIL', 'api_timeout_enabled', f'timeout={settings.api_protection.timeout_seconds}')
provider = settings.delta_processor.reference_data_provider
emit('PASS' if provider in {'jiandaoyun_sqlite', 'csv'} else 'FAIL', 'reference_data_provider_enabled', f'provider={provider}')
emit('PASS' if provider == 'csv' or settings.jiandaoyun.snapshot_db_path else 'FAIL', 'jdy_snapshot_db_path_configured', f'path={settings.jiandaoyun.snapshot_db_path}')
PY
)
if [[ -s /tmp/audit-hardening-python.err ]]; then
  cat /tmp/audit-hardening-python.err >&2
  fail python_audit_completed
fi

metric warnings "$warnings"
metric failures "$failures"
if [[ "$failures" -gt 0 ]]; then
  exit 1
fi
exit 0
