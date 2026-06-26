"""Integration tests for the complete MVP request-to-work-order flow.

These tests intentionally exercise the real FastAPI app, SQLAlchemy models, and
worker service trigger so local verification matches the manual deployment path.
"""

from __future__ import annotations

from io import BytesIO
import os
import time
from urllib.parse import quote

import yaml
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.config import reset_settings_cache
from app.db.session import reset_db_cache
from app.main import create_app
from app.services.wecom_callback import WeComCallbackService


def _login(client, user_id: str, password: str, *, target_role: str | None = None) -> dict[str, str]:
    body: dict = {'user_id': user_id, 'password': password}
    if target_role:
        body['target_role'] = target_role
    response = client.post('/api/auth/login', json=body)
    assert response.status_code == 200
    data = response.json()
    assert data.get('access_token'), data
    token = data['access_token']
    return {'Authorization': f'Bearer {token}'}


def test_embedded_worker_processes_request_without_manual_run_once(test_config_path):
    """API-only deployment should process queued jobs without a second worker.

    Most integration tests keep `worker.mode=manual` so they can assert each
    workflow transition step by step. This test flips the same config to
    `embedded` and proves the API startup hook consumes `async_jobs` in the
    background after a customer submission.
    """

    with test_config_path.open('r', encoding='utf-8') as handle:
        config = yaml.safe_load(handle)
    config['worker']['mode'] = 'embedded'
    config['worker']['poll_interval_seconds'] = 0.05
    with test_config_path.open('w', encoding='utf-8') as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)

    old_config_path = os.environ.get('APP_CONFIG_PATH')
    os.environ['APP_CONFIG_PATH'] = str(test_config_path)
    reset_settings_cache()
    reset_db_cache()
    app = create_app()
    try:
        with TestClient(app) as embedded_client:
            create_response = embedded_client.post(
                '/api/mini/requests',
                json={
                    'customer_name': '自动处理客户',
                    'customer_phone': '13800001234',
                    'vehicle_plate': '粤B00001',
                    'location': '2号楼101',
                    'problem_type': '空调故障',
                    'problem_desc': '提交后应由 API 内嵌 worker 自动处理',
                },
            )
            assert create_response.status_code == 200
            request_id = create_response.json()['request_id']

            detail = {}
            for _ in range(30):
                detail = embedded_client.get(f'/api/mini/requests/{request_id}').json()
                if detail['request']['status'] == 'PENDING_REVIEW':
                    break
                time.sleep(0.1)

            assert detail['request']['status'] == 'PENDING_REVIEW'
            assert {plan['plan_code'] for plan in detail['plans']} == {'A', 'B', 'C'}
    finally:
        if old_config_path is None:
            os.environ.pop('APP_CONFIG_PATH', None)
        else:
            os.environ['APP_CONFIG_PATH'] = old_config_path
        reset_settings_cache()
        reset_db_cache()


def test_full_request_review_and_redispatch_flow(client):
    dispatcher_headers = _login(client, 'dispatch_admin', 'dispatch_login')
    admin_headers = _login(client, 'admin_owen', 'owen_login')

    runtime_config_response = client.get('/api/public/runtime-config')
    assert runtime_config_response.status_code == 200
    runtime_config = runtime_config_response.json()
    assert runtime_config['opsBaseUrl'] == 'http://testserver/ops'
    assert runtime_config['adminBaseUrl'] == 'http://testserver/admin'
    assert runtime_config['engineerBaseUrl'] == 'http://testserver/engineer'
    assert runtime_config['customerBaseUrl'] == 'http://testserver/customer'
    engineer_ids = {
        item['userid']
        for item in runtime_config['internalUsers']
        if 'engineer' in (item.get('roles') or [])
    }
    assert engineer_ids == {'zhanggong', 'wanggong'}

    upload_response = client.post(
        '/api/mini/attachments',
        files={'file': ('fault-photo.txt', BytesIO(b'mock attachment payload'), 'text/plain')},
    )
    assert upload_response.status_code == 200
    attachment = upload_response.json()
    assert attachment['url'].startswith('http://testserver/public/uploads/')

    create_response = client.post(
        '/api/mini/requests',
        json={
            'customer_name': '测试客户',
            'customer_phone': '13800000001',
            'vehicle_plate': '粤B12345',
            'location': '1号楼201',
            'problem_type': '空调故障',
            'problem_desc': '室内机有风但不制冷',
            'attachments': [attachment['url']],
        },
    )
    assert create_response.status_code == 200
    request_payload = create_response.json()
    request_id = request_payload['request_id']
    assert request_payload['status'] == 'SUBMITTED'

    worker_response = client.post('/api/internal/worker/run-once')
    assert worker_response.status_code == 200
    assert worker_response.json()['processed_jobs'] == 1

    reviews_response = client.get('/api/ops/reviews', headers=dispatcher_headers)
    assert reviews_response.status_code == 200
    reviews = reviews_response.json()
    assert len(reviews) == 1
    assert reviews[0]['status'] == 'PENDING_REVIEW'

    detail_response = client.get(f'/api/ops/reviews/{request_id}', headers=dispatcher_headers)
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert len(detail['plans']) == 3
    assert {plan['plan_code'] for plan in detail['plans']} == {'A', 'B', 'C'}

    mini_detail_response = client.get(f'/api/mini/requests/{request_id}')
    assert mini_detail_response.status_code == 200
    mini_detail = mini_detail_response.json()
    assert mini_detail['request']['status'] == 'PENDING_REVIEW'
    assert mini_detail['request']['vehicle_plate'] == '粤B12345'
    assert mini_detail['attachments'] == [attachment['url']]
    assert len(mini_detail['plans']) == 3

    decision_response = client.post(
        f'/api/ops/reviews/{request_id}/decision',
        json={
            'decision_type': 'CUSTOM',
            'base_plan_code': 'B',
            'reviewer_name': '调度员王敏',
            'comment': '基于方案B微调',
            'final_plan': {
                'title': '方案B-人工调整版',
                'engineer_name': '赵工',
                'engineer_wecom_userid': 'zhaogong',
                'scheduled_at': '2026-05-06 09:30:00',
                'task_content': '补充制冷剂并检查外机',
            },
        },
        headers=dispatcher_headers,
    )
    assert decision_response.status_code == 200
    decision_payload = decision_response.json()
    assert decision_payload['request_status'] == 'COMPLETED'

    request_list_response = client.get('/api/ops/requests?status=COMPLETED', headers=dispatcher_headers)
    assert request_list_response.status_code == 200
    completed_requests = request_list_response.json()
    assert len(completed_requests) == 1
    assert completed_requests[0]['id'] == request_id

    ops_request_detail_response = client.get(f'/api/ops/requests/{request_id}', headers=dispatcher_headers)
    assert ops_request_detail_response.status_code == 200
    ops_request_detail = ops_request_detail_response.json()
    assert ops_request_detail['request']['problem_desc'] == '室内机有风但不制冷'
    assert ops_request_detail['attachments'] == [attachment['url']]
    assert len(ops_request_detail['decisions']) == 1

    work_orders_response = client.get('/api/ops/work-orders', headers=dispatcher_headers)
    assert work_orders_response.status_code == 200
    work_orders = work_orders_response.json()
    assert len(work_orders) == 1
    work_order = work_orders[0]
    assert work_order['engineer_name'] == '赵工'
    assert work_order['status'] == 'DISPATCHED'

    mini_work_orders_response = client.get('/api/mini/work-orders?phone=13800000001')
    assert mini_work_orders_response.status_code == 200
    mini_work_orders = mini_work_orders_response.json()
    assert len(mini_work_orders) == 1
    assert mini_work_orders[0]['work_order_no'] == work_order['work_order_no']

    work_order_detail_response = client.get(f"/api/ops/work-orders/{work_order['id']}", headers=dispatcher_headers)
    assert work_order_detail_response.status_code == 200
    work_order_detail = work_order_detail_response.json()
    assert work_order_detail['request']['request_no'] == request_payload['request_no']
    assert work_order_detail['events'][0]['event_type'] == 'CREATED'

    mini_work_order_detail_response = client.get(f"/api/mini/work-orders/{work_order['id']}")
    assert mini_work_order_detail_response.status_code == 200
    mini_work_order_detail = mini_work_order_detail_response.json()
    assert mini_work_order_detail['work_order']['engineer_name'] == '赵工'

    redispatch_response = client.post(
        f"/api/ops/work-orders/{work_order['id']}/redispatch",
        json={
            'engineer_name': '王工',
            'engineer_wecom_userid': 'wanggong',
            'scheduled_at': '2026-05-07 15:00:00',
            'task_content': '改派后再次检查外机与冷媒压力',
            'remark': '原工程师时间冲突，改派',
        },
        headers=admin_headers,
    )
    assert redispatch_response.status_code == 200
    redispatched = redispatch_response.json()
    assert redispatched['engineer_name'] == '王工'
    assert redispatched['dispatch_count'] == 2

    summary_response = client.get('/api/ops/dashboard/summary', headers=dispatcher_headers)
    assert summary_response.status_code == 200
    summary = summary_response.json()
    assert summary['pending_review_requests'] == 0
    assert summary['completed_requests'] == 1
    assert summary['dispatched_work_orders'] == 1


def test_role_permissions_and_engineer_scope(client):
    dispatcher_headers = _login(client, 'dispatch_admin', 'dispatch_login')
    admin_headers = _login(client, 'admin_owen', 'owen_login')
    engineer_headers = _login(client, 'zhanggong', 'engineer_login')

    create_response = client.post(
        '/api/mini/requests',
        json={
            'customer_name': '测试客户',
            'customer_phone': '13800000002',
            'vehicle_plate': '沪A88888',
            'location': '2号楼301',
            'problem_type': '照明故障',
            'problem_desc': '办公室灯具不亮',
        },
    )
    request_id = create_response.json()['request_id']
    client.post('/api/internal/worker/run-once')

    decision_response = client.post(
        f'/api/ops/reviews/{request_id}/decision',
        json={
            'decision_type': 'USE_A',
            'reviewer_name': '调度员 王敏',
        },
        headers=dispatcher_headers,
    )
    assert decision_response.status_code == 200
    work_order_id = decision_response.json()['work_order_id']

    # 调度员可以查看请求和工单，但不能执行管理员专属的重派发。
    assert client.get('/api/ops/requests', headers=dispatcher_headers).status_code == 200
    assert client.get('/api/ops/work-orders', headers=dispatcher_headers).status_code == 200
    assert client.post(
        f'/api/ops/work-orders/{work_order_id}/redispatch',
        json={
            'engineer_name': '王工',
            'engineer_wecom_userid': 'wanggong',
            'scheduled_at': '2026-05-08 10:00:00',
            'remark': '调度员尝试改派',
        },
        headers=dispatcher_headers,
    ).status_code == 403

    # 管理员拥有完整内部权限。
    assert client.post(
        f'/api/ops/work-orders/{work_order_id}/redispatch',
        json={
            'engineer_name': '张工',
            'engineer_wecom_userid': 'zhanggong',
            'scheduled_at': '2026-05-08 11:00:00',
            'remark': '管理员确认排期',
        },
        headers=admin_headers,
    ).status_code == 200

    # 工程师不能访问共享管理端，只能看自己名下工单。
    assert client.get('/api/ops/requests', headers=engineer_headers).status_code == 403
    mine_response = client.get('/api/engineer/work-orders', headers=engineer_headers)
    assert mine_response.status_code == 200
    mine = mine_response.json()
    assert len(mine) == 1
    assert mine[0]['engineer_wecom_userid'] == 'zhanggong'

    my_detail = client.get(f'/api/engineer/work-orders/{work_order_id}', headers=engineer_headers)
    assert my_detail.status_code == 200
    assert my_detail.json()['work_order']['id'] == work_order_id

    progress_response = client.post(
        f'/api/engineer/work-orders/{work_order_id}/progress',
        json={'status': 'IN_PROGRESS', 'remark': '已到现场开始排查'},
        headers=engineer_headers,
    )
    assert progress_response.status_code == 200
    assert progress_response.json()['status'] == 'IN_PROGRESS'

    in_progress_summary = client.get('/api/ops/dashboard/summary', headers=dispatcher_headers).json()
    assert in_progress_summary['dispatched_work_orders'] == 1
    assert in_progress_summary['in_progress_work_orders'] == 1
    assert in_progress_summary['done_work_orders'] == 0

    done_response = client.post(
        f'/api/engineer/work-orders/{work_order_id}/progress',
        json={'status': 'DONE', 'remark': '已处理完成'},
        headers=engineer_headers,
    )
    assert done_response.status_code == 200
    assert done_response.json()['status'] == 'DONE'

    done_summary = client.get('/api/ops/dashboard/summary', headers=dispatcher_headers).json()
    assert done_summary['dispatched_work_orders'] == 1
    assert done_summary['in_progress_work_orders'] == 0
    assert done_summary['done_work_orders'] == 1

    mini_request_detail_response = client.get(f'/api/mini/requests/{request_id}')
    assert mini_request_detail_response.status_code == 200
    mini_request_detail = mini_request_detail_response.json()
    assert mini_request_detail['work_orders'][0]['status'] == 'DONE'
    assert mini_request_detail['work_orders'][0]['updated_at']

    # 已完成工单不能再取消。
    assert client.post(
        f'/api/ops/work-orders/{work_order_id}/cancel',
        json={'remark': '管理员尝试取消已完成工单'},
        headers=admin_headers,
    ).status_code == 400


def test_admin_can_cancel_not_finished_work_order(client):
    dispatcher_headers = _login(client, 'dispatch_admin', 'dispatch_login')
    admin_headers = _login(client, 'admin_owen', 'owen_login')

    create_response = client.post(
        '/api/mini/requests',
        json={
            'customer_name': '取消场景客户',
            'customer_phone': '13800000003',
            'vehicle_plate': '京C66666',
            'location': '3号楼101',
            'problem_type': '门锁故障',
            'problem_desc': '门锁松动，需要处理',
        },
    )
    request_id = create_response.json()['request_id']
    client.post('/api/internal/worker/run-once')
    decision_response = client.post(
        f'/api/ops/reviews/{request_id}/decision',
        json={'decision_type': 'USE_A', 'reviewer_name': '调度员 王敏'},
        headers=dispatcher_headers,
    )
    work_order_id = decision_response.json()['work_order_id']

    cancel_response = client.post(
        f'/api/ops/work-orders/{work_order_id}/cancel',
        json={'remark': '客户已自行处理，无需上门'},
        headers=admin_headers,
    )
    assert cancel_response.status_code == 200
    assert cancel_response.json()['status'] == 'CANCELLED'

    detail_response = client.get(f'/api/ops/work-orders/{work_order_id}', headers=admin_headers)
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail['work_order']['status'] == 'CANCELLED'
    assert detail['events'][0]['event_type'] == 'CANCELLED'


def test_material_options_returns_clear_error_when_delta_disabled(client):
    """Mock-mode deployments should not expose a generic 500 for material lookup."""

    dispatcher_headers = _login(client, 'dispatch_admin', 'dispatch_login')
    response = client.post(
        '/api/mini/requests',
        json={
            'customer_name': 'Mock 客户',
            'customer_phone': '13800000001',
            'vehicle_plate': '粤B00001',
            'location': '测试地点',
            'problem_type': '测试',
            'problem_desc': 'mock 模式不应加载 Delta 物料表',
        },
    )
    assert response.status_code == 200
    request_id = response.json()['request_id']

    material_response = client.get(f'/api/ops/requests/{request_id}/material-options', headers=dispatcher_headers)

    assert material_response.status_code == 400
    assert '未启用 Delta' in material_response.json()['detail']


def test_login_multi_role_requires_selection_or_target_role(client):
    response = client.post('/api/auth/login', json={'user_id': 'both_roles', 'password': 'both_login'})
    assert response.status_code == 200
    data = response.json()
    assert data['need_role_selection'] is True
    assert not data['access_token']
    assert set(data['available_roles']) == {'admin', 'dispatcher'}


def test_switch_role_endpoint(client):
    first = client.post(
        '/api/auth/login',
        json={'user_id': 'both_roles', 'password': 'both_login', 'target_role': 'admin'},
    )
    assert first.status_code == 200
    assert first.json()['role'] == 'admin'
    token = first.json()['access_token']

    second = client.post(
        '/api/auth/switch-role',
        json={'role': 'dispatcher'},
        headers={'Authorization': f'Bearer {token}'},
    )
    assert second.status_code == 200
    payload = second.json()
    assert payload['role'] == 'dispatcher'
    assert payload['access_token']


def test_wecom_callback_routes_support_verification_and_minimal_ack(client):
    settings = get_settings()
    settings.notifications.provider = 'wecom'
    settings.wecom.token = 'callback-token'
    settings.wecom.aes_key = 'abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG'
    settings.wecom.corp_id = 'ww-test-corp'
    timestamp = '1714900002'
    nonce = 'nonce-3'
    encrypted, signature = WeComCallbackService.encrypt_for_test(
        token=settings.wecom.token,
        aes_key=settings.wecom.aes_key,
        corp_id=settings.wecom.corp_id,
        plaintext='verification-ok',
        nonce=nonce,
        timestamp=timestamp,
    )

    verify_response = client.get(
        f"/api/wecom/callback?msg_signature={signature}&timestamp={timestamp}&nonce={nonce}&echostr={quote(encrypted, safe='')}"
    )
    assert verify_response.status_code == 200
    assert verify_response.text == 'verification-ok'

    event_encrypted, event_signature = WeComCallbackService.encrypt_for_test(
        token=settings.wecom.token,
        aes_key=settings.wecom.aes_key,
        corp_id=settings.wecom.corp_id,
        plaintext='<xml><ToUserName><![CDATA[ww-test-corp]]></ToUserName><Event><![CDATA[test]]></Event></xml>',
        nonce=nonce,
        timestamp=timestamp,
    )
    post_response = client.post(
        f'/api/wecom/callback?msg_signature={event_signature}&timestamp={timestamp}&nonce={nonce}',
        data=f'<xml><Encrypt><![CDATA[{event_encrypted}]]></Encrypt></xml>',
        headers={'Content-Type': 'application/xml'},
    )
    assert post_response.status_code == 200
    assert post_response.text == 'success'
