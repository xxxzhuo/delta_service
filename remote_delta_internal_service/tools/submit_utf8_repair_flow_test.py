#!/usr/bin/env python3
"""Submit a UTF-8 repair-flow smoke test without shell encoding loss.

Keep this file ASCII-only. Chinese defaults are written as unicode escapes and
decoded by Python on the server before posting JSON. This avoids Windows shell
or SSH code-page conversion turning test payload text into question marks.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import time
import urllib.request


DEFAULT_ROOT = Path('/mnt/data/services/delta_internal_service')
DEFAULT_API_BASE = 'https://www.deltaev.cn/customer_request/api'


def default_payload() -> dict:
    """Return the verified UTF-8 payload used for production smoke tests."""

    return {
        'customer_name': '\u4e0a\u6e7e\u7164\u77ff',
        'customer_phone': '13900006225',
        'vehicle_plate': 'Z1201',
        'location': '\u4e0a\u6e7e\u7164\u77ff',
        'problem_type': '\u673a\u68b0',
        'problem_desc': (
            'CSV\u5207\u6362\u540e\u771f\u5b9e\u5386\u53f2\u6848\u4f8b'
            '\u6d41\u7a0b\u6d4b\u8bd5\uff1a\u8f66\u8f86\u4f20\u52a8\u8f74'
            '\u5f02\u54cd\u660e\u663e\uff0c\u8bf7\u6839\u636e\u5386\u53f2'
            '\u6848\u4f8b\u548c\u7269\u6599\u8bc1\u636e\u751f\u6210\u7ef4'
            '\u4fee\u65b9\u6848\u3002'
        ),
        'service_suspension': True,
        'attachments': [],
        'wechat_openid': 'csv-wecom-flow-test-utf8-escaped',
    }


def read_rows(csv_dir: Path, name: str) -> list[dict[str, str]]:
    path = csv_dir / f'{name}.csv'
    if not path.exists():
        return []
    with path.open('r', encoding='utf-8-sig', newline='') as handle:
        return list(csv.DictReader(handle))


def counts(csv_dir: Path) -> dict[str, int]:
    names = [
        'repair_requests',
        'async_jobs',
        'request_processing_results',
        'request_plans',
        'notification_outbox',
        'notification_logs',
        'work_orders',
        'schedule_assignments',
        'engineer_identity_map',
    ]
    return {name: len(read_rows(csv_dir, name)) for name in names}


def post_json(api_base: str, path: str, payload: dict, timeout: int = 180) -> tuple[int, str]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(
        api_base.rstrip('/') + path,
        data=body,
        headers={'Content-Type': 'application/json; charset=utf-8'},
        method='POST',
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.read().decode('utf-8')


def latest_summary(csv_dir: Path) -> dict:
    requests = read_rows(csv_dir, 'repair_requests')
    jobs = read_rows(csv_dir, 'async_jobs')
    results = read_rows(csv_dir, 'request_processing_results')
    plans = read_rows(csv_dir, 'request_plans')
    logs = read_rows(csv_dir, 'notification_logs')

    summary: dict = {
        'request': None,
        'job': None,
        'result': None,
        'plans': [],
        'notification': None,
    }
    if requests:
        row = requests[-1]
        summary['request'] = {
            key: row.get(key, '')
            for key in [
                'id',
                'request_no',
                'customer_name',
                'vehicle_plate',
                'location',
                'problem_type',
                'problem_desc',
                'status',
            ]
        }
    if jobs:
        row = jobs[-1]
        summary['job'] = {
            key: row.get(key, '')
            for key in ['id', 'job_type', 'biz_id', 'status', 'error_message']
        }
    if results:
        row = results[-1]
        result_json = {}
        try:
            result_json = json.loads(row.get('result_json') or '{}')
        except json.JSONDecodeError:
            result_json = {}
        history = result_json.get('history_evidence_summary') or {}
        summary['result'] = {
            'processor_status': row.get('processor_status', ''),
            'snapshot': row.get('data_snapshot_id', ''),
            'similar_cases': [
                item.get('request_id')
                for item in (result_json.get('similar_cases') or [])[:5]
            ],
            'weak_cases': [
                item.get('request_id')
                for item in (history.get('weak_cases') or [])[:5]
            ],
            'manual_review_reasons': result_json.get('manual_review_reasons_readable') or [],
        }
    summary['plans'] = [
        {
            key: row.get(key, '')
            for key in ['plan_code', 'title', 'engineer_name', 'engineer_wecom_userid', 'scheduled_at']
        }
        for row in plans[-3:]
    ]
    if logs:
        row = logs[-1]
        summary['notification'] = {
            key: row.get(key, '')
            for key in ['biz_type', 'receiver', 'message_type', 'status']
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description='Submit a UTF-8 repair-flow smoke test.')
    parser.add_argument('--root', default=str(DEFAULT_ROOT))
    parser.add_argument('--api-base', default=DEFAULT_API_BASE)
    parser.add_argument('--wait-seconds', type=int, default=180)
    parser.add_argument('--skip-worker-run-once', action='store_true')
    args = parser.parse_args()

    root = Path(args.root)
    csv_dir = root / '.local/runtime/business-csv'
    payload = default_payload()

    print('payload_preview=' + json.dumps(payload, ensure_ascii=False))
    print('before_counts=' + json.dumps(counts(csv_dir), ensure_ascii=False, sort_keys=True))
    status, body = post_json(args.api_base, '/mini/requests', payload)
    print(f'create_status={status}')
    print(f'create_body={body}')
    created = json.loads(body)

    deadline = time.time() + args.wait_seconds
    while time.time() < deadline:
        jobs = read_rows(csv_dir, 'async_jobs')
        if any(
            row.get('biz_id') == str(created['request_id'])
            and row.get('status') in {'DONE', 'FAILED'}
            for row in jobs
        ):
            break
        time.sleep(2)

    if not args.skip_worker_run_once:
        try:
            worker_status, worker_body = post_json(args.api_base, '/internal/worker/run-once', {})
            print(f'worker_status={worker_status}')
            print(f'worker_body={worker_body}')
        except Exception as exc:  # pragma: no cover - smoke-test diagnostics
            print(f'worker_error={exc!r}')

    print('after_counts=' + json.dumps(counts(csv_dir), ensure_ascii=False, sort_keys=True))
    print('latest_summary=' + json.dumps(latest_summary(csv_dir), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
