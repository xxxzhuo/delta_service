"""Integration tests for the real Delta processor worker path.

These tests run the host FastAPI app with `delta_processor` enabled and use the
case Excel files as the reference-data snapshot. They prove the worker can store
the full Delta result, map each processor status to the existing request flow,
expose the stable processing/customer-progress display DTOs, and leave the human
review gate intact for completed/fallback cases.
"""

from __future__ import annotations

from pathlib import Path
import os

import pytest
import yaml
from fastapi.testclient import TestClient

from app.core.config import reset_settings_cache
from app.db.session import reset_db_cache
from app.db.session import get_session_factory
from app.main import create_app
from app.models.entities import RequestProcessingResult


REFERENCE_DATA_DIR = Path(__file__).resolve().parents[4] / 'meta-workflow-creator' / 'cases' / 'customer_support_Delta' / 'inputs'


@pytest.fixture()
def delta_client(test_config_path: Path):
    """Create a TestClient with the real Delta processor enabled."""

    with test_config_path.open('r', encoding='utf-8') as handle:
        config = yaml.safe_load(handle)
    config['delta_processor']['enabled'] = True
    config['delta_processor']['mode'] = 'delta'
    config['delta_processor']['reference_data_provider'] = 'excel'
    config['delta_processor']['reference_data_dir'] = str(REFERENCE_DATA_DIR)
    config['worker']['max_retry'] = 1
    with test_config_path.open('w', encoding='utf-8') as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)

    old_config_path = os.environ.get('APP_CONFIG_PATH')
    os.environ['APP_CONFIG_PATH'] = str(test_config_path)
    reset_settings_cache()
    reset_db_cache()
    app = create_app()
    with TestClient(app) as client:
        yield client
    if old_config_path is None:
        os.environ.pop('APP_CONFIG_PATH', None)
    else:
        os.environ['APP_CONFIG_PATH'] = old_config_path
    reset_settings_cache()
    reset_db_cache()


def _submit(delta_client, *, vehicle_plate: str, problem_desc: str, service_suspension: bool = False) -> int:
    response = delta_client.post(
        '/api/mini/requests',
        json={
            'customer_name': '测试客户',
            'customer_phone': '13800009999',
            'vehicle_plate': vehicle_plate,
            'location': '陕西省榆林市',
            'problem_type': '矿车故障',
            'problem_desc': problem_desc,
            'service_suspension': service_suspension,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()['request_id']


def _run_worker(delta_client) -> None:
    response = delta_client.post('/api/internal/worker/run-once')
    assert response.status_code == 200, response.text
    assert response.json()['processed_jobs'] == 1


OPEN_STAGE_SETUPS = {
    'textual_rule': {
        'history_retrieval': {'mode': 'textual_rule', 'top_k_raw': 10, 'top_k_context': 5},
        'issue_analysis': {'mode': 'textual_rule', 'save_intermediate_steps': True},
        'material_matching': {'mode': 'textual_rule', 'mark_similar_materials': True},
    },
    'local_model': {
        'history_retrieval': {'mode': 'local_model', 'top_k_raw': 10, 'top_k_context': 5},
        'issue_analysis': {'mode': 'local_model', 'save_intermediate_steps': True},
        'material_matching': {'mode': 'local_model', 'mark_similar_materials': True},
    },
    'textual_llm': {
        'history_retrieval': {'mode': 'textual_llm', 'top_k_raw': 10, 'top_k_context': 5},
        'issue_analysis': {'mode': 'textual_llm', 'save_intermediate_steps': True},
        'material_matching': {'mode': 'textual_llm', 'mark_similar_materials': True},
    },
    'local_model_llm': {
        'history_retrieval': {'mode': 'local_model_llm', 'top_k_raw': 10, 'top_k_context': 5},
        'issue_analysis': {'mode': 'local_model_llm', 'save_intermediate_steps': True},
        'material_matching': {'mode': 'local_model_llm', 'mark_similar_materials': True},
    },
    'llm_only': {
        'history_retrieval': {'mode': 'llm_only', 'top_k_raw': 10, 'top_k_context': 5},
        'issue_analysis': {'mode': 'llm_only', 'save_intermediate_steps': True},
        'material_matching': {'mode': 'llm_only', 'mark_similar_materials': True},
    },
}


def _dispatcher_headers(delta_client) -> dict[str, str]:
    response = delta_client.post(
        '/api/auth/login',
        json={'user_id': 'dispatch_admin', 'password': 'dispatch_login', 'target_role': 'dispatcher'},
    )
    assert response.status_code == 200, response.text
    return {'Authorization': f"Bearer {response.json()['access_token']}"}


@pytest.fixture(params=list(OPEN_STAGE_SETUPS))
def delta_open_stage_client(test_config_path: Path, request):
    """Create a Delta TestClient with one explicit open-stage setup enabled."""

    with test_config_path.open('r', encoding='utf-8') as handle:
        config = yaml.safe_load(handle)
    config['delta_processor']['enabled'] = True
    config['delta_processor']['mode'] = 'delta'
    config['delta_processor']['reference_data_provider'] = 'excel'
    config['delta_processor']['reference_data_dir'] = str(REFERENCE_DATA_DIR)
    config['delta_processor']['open_analysis'] = OPEN_STAGE_SETUPS[request.param]
    config['delta_processor']['semantic']['embedding_provider'] = 'textual'
    config['delta_processor']['semantic']['reranker_provider'] = 'textual'
    config['delta_processor']['llm']['provider'] = 'fake'
    config['delta_processor']['llm']['model'] = 'qwen3.7'
    config['worker']['max_retry'] = 1
    with test_config_path.open('w', encoding='utf-8') as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)

    old_config_path = os.environ.get('APP_CONFIG_PATH')
    os.environ['APP_CONFIG_PATH'] = str(test_config_path)
    reset_settings_cache()
    reset_db_cache()
    app = create_app()
    with TestClient(app) as client:
        yield client, request.param
    if old_config_path is None:
        os.environ.pop('APP_CONFIG_PATH', None)
    else:
        os.environ['APP_CONFIG_PATH'] = old_config_path
    reset_settings_cache()
    reset_db_cache()


def test_delta_open_stage_setups_run_end_to_end(delta_open_stage_client) -> None:
    """Each all-stage mode setup should run through the real worker/review pipeline."""

    client, setup_name = delta_open_stage_client
    request_id = _submit(client, vehicle_plate='青KDC015', problem_desc='前大灯不亮', service_suspension=True)

    _run_worker(client)
    detail = client.get(f'/api/mini/requests/{request_id}').json()
    processing = detail['processing_result']
    analysis = processing['analysis'] or processing['order'] or processing['human_fallback'] or {}

    assert detail['request']['status'] in {'PENDING_REVIEW', 'WAITING_SPARE'}
    assert processing['processor_name'] == 'delta_customer_request'
    assert processing['processor_status'] in {'completed', 'human_fallback', 'waiting_spare'}
    trace = analysis['open_stage_trace']
    assert trace['history_retrieval_mode'] == setup_name
    assert trace['issue_analysis_mode'] == setup_name
    assert trace['material_matching_mode'] == setup_name
    if setup_name in {'textual_llm', 'local_model_llm', 'llm_only'}:
        assert analysis['llm_analysis']['provider'] == 'fake'
        assert analysis['llm_analysis']['model'] == 'qwen3.7'


def test_delta_explicit_open_stage_modes_run_end_to_end(test_config_path: Path) -> None:
    """Mixed per-stage modes should run without any legacy strategy mapping."""

    with test_config_path.open('r', encoding='utf-8') as handle:
        config = yaml.safe_load(handle)
    config['delta_processor']['enabled'] = True
    config['delta_processor']['mode'] = 'delta'
    config['delta_processor']['reference_data_provider'] = 'excel'
    config['delta_processor']['reference_data_dir'] = str(REFERENCE_DATA_DIR)
    config['delta_processor']['semantic']['embedding_provider'] = 'textual'
    config['delta_processor']['llm']['provider'] = 'fake'
    config['delta_processor']['open_analysis'] = {
        'history_retrieval': {'mode': 'local_model_llm', 'top_k_raw': 10, 'top_k_context': 5},
        'issue_analysis': {'mode': 'llm_only', 'save_intermediate_steps': True},
        'material_matching': {'mode': 'textual_llm', 'mark_similar_materials': True},
    }
    config['worker']['max_retry'] = 1
    with test_config_path.open('w', encoding='utf-8') as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)

    old_config_path = os.environ.get('APP_CONFIG_PATH')
    os.environ['APP_CONFIG_PATH'] = str(test_config_path)
    reset_settings_cache()
    reset_db_cache()
    app = create_app()
    try:
        with TestClient(app) as client:
            request_id = _submit(client, vehicle_plate='青K.DZ020', problem_desc='左下摆臂球头磨损，减震器漏油')
            _run_worker(client)
            detail = client.get(f'/api/mini/requests/{request_id}').json()
    finally:
        if old_config_path is None:
            os.environ.pop('APP_CONFIG_PATH', None)
        else:
            os.environ['APP_CONFIG_PATH'] = old_config_path
        reset_settings_cache()
        reset_db_cache()

    fallback = detail['processing_result']['human_fallback']
    trace = fallback['open_stage_trace']
    assert trace['history_retrieval_mode'] == 'local_model_llm'
    assert trace['issue_analysis_mode'] == 'llm_only'
    assert trace['material_matching_mode'] == 'textual_llm'
    assert fallback['llm_analysis']['provider'] == 'fake'
    assert fallback['material_review_flags'][0]['flag'] == '存在相似物料'


def test_delta_open_stage_history_cleans_material_evidence(delta_open_stage_client) -> None:
    """History evidence should not aggregate placeholder or opposite-direction spares."""

    client, setup_name = delta_open_stage_client
    if setup_name != 'local_model':
        pytest.skip('material evidence cleanup is pinned on the local-model retrieval setup')
    request_id = _submit(client, vehicle_plate='青K.DZ020', problem_desc='左下摆臂球头磨损，减震器漏油')

    _run_worker(client)
    detail = client.get(f'/api/mini/requests/{request_id}').json()
    fallback = detail['processing_result']['human_fallback']
    serialized = str(fallback)

    assert fallback['open_stage_trace']['history_retrieval_mode'] == 'local_model'
    assert set(fallback['spare_in_history']) == {'减震器组件', '前悬左下摆臂组件 规格:2901-00003'}
    assert '.' not in fallback['spare_in_history']
    assert '前悬右下摆臂组件' not in fallback['spare_in_history']
    assert '螺栓 规格:M16*1.5*230' not in serialized


def test_delta_completed_result_generates_review_plans(delta_client) -> None:
    request_id = _submit(delta_client, vehicle_plate='青KDC015', problem_desc='前大灯不亮', service_suspension=True)

    _run_worker(delta_client)
    detail = delta_client.get(f'/api/mini/requests/{request_id}').json()

    assert detail['request']['status'] == 'PENDING_REVIEW'
    assert detail['request']['service_suspension'] is True
    assert detail['processing_result']['processor_status'] == 'completed'
    assert detail['processing_view']['display_kind'] == 'order_ready'
    assert detail['customer_progress']['status_text'] == '待处理'
    assert detail['processing_result']['data_snapshot_id'].startswith('excel:')
    assert {plan['plan_code'] for plan in detail['plans']} == {'A'}
    assert any('维修方案' in plan['content']['task_content'] for plan in detail['plans'])


def test_delta_request_material_options_use_current_vehicle_parts_sheet(delta_client) -> None:
    request_id = _submit(delta_client, vehicle_plate='青KDC015', problem_desc='弯臂断')

    response = delta_client.get(
        f'/api/ops/requests/{request_id}/material-options',
        headers=_dispatcher_headers(delta_client),
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload['vehicle_plate'] == '青KDC015'
    assert payload['parts_sheet_name']
    assert payload['options']
    assert {'code', 'name', 'quantity', 'sheet'} <= set(payload['options'][0])


def test_delta_human_fallback_stays_in_review_with_manual_plan(delta_client) -> None:
    request_id = _submit(delta_client, vehicle_plate='青KDC015', problem_desc='未知备件导致车辆异响，需要人工确认物料')

    _run_worker(delta_client)
    detail = delta_client.get(f'/api/mini/requests/{request_id}').json()

    assert detail['request']['status'] == 'PENDING_REVIEW'
    assert detail['processing_result']['processor_status'] == 'human_fallback'
    assert detail['processing_view']['display_kind'] == 'material_review'
    assert detail['customer_progress']['status_text'] == '待处理，客服将联系您'
    assert len(detail['plans']) == 1
    assert detail['plans'][0]['plan_code'] == 'A'
    assert '人工确认' in detail['plans'][0]['summary']
    assert detail['processing_result']['human_fallback']


def test_delta_specific_history_match_avoids_generic_leak_material(delta_client) -> None:
    """A precise suspension/leak request should not inherit generic oil-seal history."""

    request_id = _submit(delta_client, vehicle_plate='青K.DZ020', problem_desc='左下摆臂球头磨损，减震器漏油')

    _run_worker(delta_client)
    detail = delta_client.get(f'/api/mini/requests/{request_id}').json()
    fallback = detail['processing_result']['human_fallback']

    assert detail['request']['status'] == 'PENDING_REVIEW'
    assert detail['request']['vehicle_plate'] == '青KDZ020'
    assert detail['processing_result']['processor_status'] == 'human_fallback'
    similar_section = next(section for section in detail['processing_view']['sections'] if section['type'] == 'similar_cases')
    assert similar_section['items'][0]['申请单号'] == 'KHFK2026022705747'
    assert similar_section['items'][0]['问题类型'] == '机械'
    assert '减震器组件' in similar_section['items'][0]['历史配料']
    assert '前悬左下摆臂组件' in similar_section['items'][0]['历史配料']
    assert fallback['confirmed_issue'] == '摆臂球头磨损严重'
    assert fallback['repair_plan'] == '摆臂球头磨损严重，更换摆臂'
    assert set(fallback['spare_in_history']) == {'减震器组件', '前悬左下摆臂组件 规格:2901-00003'}
    assert set(fallback['spare_unknown']) == {'减震器组件'}
    match_review = fallback['spare_match_review']
    shock_review = next(item for item in match_review if item['history_name'] == '减震器组件')
    arm_review = next(item for item in match_review if item['history_name'].startswith('前悬左下摆臂组件'))
    assert shock_review['status'] == 'matched_code_map_missing'
    assert shock_review['selected_candidate']['parts_code'] == 'XS-Z-2901-00048-00-5'
    assert arm_review['status'] == 'matched_ready'
    material_review_section = next(section for section in detail['processing_view']['sections'] if section['type'] == 'material_match_review')
    assert any(item['历史物料'] == '减震器组件' and item['当前物料编码'] == 'XS-Z-2901-00048-00-5' for item in material_review_section['items'])
    evidence_section = next(section for section in detail['processing_view']['sections'] if section['type'] == 'history_evidence_summary')
    assert evidence_section['items'][0]['证据类型'] == '支持案例'
    assert '合式油封(氢化丁晴） 110*140*16' not in fallback['spare_in_history']


def test_delta_waiting_spare_sets_waiting_status_without_plans(delta_client) -> None:
    request_id = _submit(delta_client, vehicle_plate='青KDC010', problem_desc='左前轮胎报废-更换左前轮胎')

    _run_worker(delta_client)
    detail = delta_client.get(f'/api/mini/requests/{request_id}').json()

    assert detail['request']['status'] == 'WAITING_SPARE'
    assert detail['processing_result']['processor_status'] == 'waiting_spare'
    assert detail['processing_view']['display_kind'] == 'waiting_spare'
    assert detail['customer_progress']['status_text'] == '备件准备中'
    assert detail['processing_result']['waiting_spare']
    assert detail['plans'] == []
    assert detail['work_orders'] == []


def test_waiting_spare_daily_reprocess_is_snapshot_idempotent(delta_client) -> None:
    request_id = _submit(delta_client, vehicle_plate='青KDC010', problem_desc='左前轮胎报废-更换左前轮胎')

    _run_worker(delta_client)
    first_detail = delta_client.get(f'/api/mini/requests/{request_id}').json()
    assert first_detail['request']['status'] == 'WAITING_SPARE'
    current_snapshot_id = first_detail['processing_result']['data_snapshot_id']

    unchanged_response = delta_client.post('/api/internal/worker/enqueue-waiting-spare-reprocess')
    assert unchanged_response.status_code == 200
    assert unchanged_response.json()['enqueued'] == 0
    assert unchanged_response.json()['skipped'][0]['reason'] == 'snapshot_unchanged'

    session = get_session_factory()()
    try:
        latest = (
            session.query(RequestProcessingResult)
            .filter(RequestProcessingResult.request_id == request_id)
            .order_by(RequestProcessingResult.created_at.desc())
            .first()
        )
        latest.data_snapshot_id = f'{current_snapshot_id}:old'
        session.commit()
    finally:
        session.close()

    changed_response = delta_client.post('/api/internal/worker/enqueue-waiting-spare-reprocess')
    assert changed_response.status_code == 200
    assert changed_response.json()['enqueued'] == 1

    _run_worker(delta_client)
    second_detail = delta_client.get(f'/api/mini/requests/{request_id}').json()
    assert second_detail['request']['status'] == 'WAITING_SPARE'
    assert len(second_detail['processing_history']) == 2
    assert second_detail['processing_history'][0]['data_snapshot_id'] == current_snapshot_id


def test_delta_failed_result_requiring_human_review_enters_review(delta_client) -> None:
    request_id = _submit(delta_client, vehicle_plate='不存在车辆001', problem_desc='车辆无法启动')

    _run_worker(delta_client)
    detail = delta_client.get(f'/api/mini/requests/{request_id}').json()

    assert detail['request']['status'] == 'PENDING_REVIEW'
    assert detail['processing_result']['processor_status'] == 'failed'
    assert detail['processing_view']['display_kind'] == 'error'
    assert detail['customer_progress']['status_text'] == '客服将联系您'
    assert detail['processing_result']['errors'][0]['code'] == 'VEHICLE_NOT_FOUND'
    assert detail['plans'][0]['plan_code'] == 'A'
    assert '人工确认' in detail['plans'][0]['title']
    reviews = delta_client.get('/api/ops/reviews?status=PENDING_REVIEW', headers=_dispatcher_headers(delta_client)).json()
    assert any(item['id'] == request_id for item in reviews)


def test_delta_missing_parts_sheet_enters_human_review(delta_client) -> None:
    """Known vehicles with unsupported car types should be dispatcher-reviewable."""

    request_id = _submit(delta_client, vehicle_plate='G-0016', problem_desc='更换驱动电机学习角度')

    _run_worker(delta_client)
    detail = delta_client.get(f'/api/mini/requests/{request_id}').json()

    assert detail['request']['status'] == 'PENDING_REVIEW'
    assert detail['processing_result']['processor_status'] == 'failed'
    assert detail['processing_result']['errors'][0]['code'] == 'PARTS_SHEET_NOT_FOUND'
    assert detail['processing_result']['errors'][0]['requires_human_review'] is True
    assert detail['plans'][0]['plan_code'] == 'A'


def test_delta_material_options_missing_parts_sheet_returns_readable_error(delta_client) -> None:
    """The manual material editor should not 500 when the vehicle model has no sheet."""

    request_id = _submit(delta_client, vehicle_plate='G-0016', problem_desc='更换驱动电机学习角度')

    response = delta_client.get(
        f'/api/ops/requests/{request_id}/material-options',
        headers=_dispatcher_headers(delta_client),
    )

    assert response.status_code == 404
    assert '未找到该车型对应的物料表' in response.json()['detail']


def test_delta_runtime_config_exposes_frontend_validation_flags(delta_client) -> None:
    response = delta_client.get('/api/public/runtime-config')

    assert response.status_code == 200
    assert response.json()['deltaProcessor'] == {
        'enabled': True,
        'requireVehiclePlate': True,
    }


def test_delta_mode_rejects_missing_vehicle_plate(delta_client) -> None:
    response = delta_client.post(
        '/api/mini/requests',
        json={
            'customer_name': '测试客户',
            'customer_phone': '13800009999',
            'location': '陕西省榆林市',
            'problem_type': '矿车故障',
            'problem_desc': '车辆无法启动',
        },
    )

    assert response.status_code == 400
    assert '车牌号' in response.text
