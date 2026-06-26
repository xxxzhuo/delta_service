from __future__ import annotations

from types import SimpleNamespace

from app.services import delta_processor
from app.services.delta_processor import DeltaPlanGenerator
from delta_customer_request.core.vehicle_plate import normalize_vehicle_plate
from delta_customer_request.reference_data.models import ReferenceDataSnapshot


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        delta_processor=SimpleNamespace(
            llm=SimpleNamespace(
                provider='none',
                base_url='',
                api_key='',
                timeout_seconds=1,
            )
        )
    )


def _snapshot() -> ReferenceDataSnapshot:
    plate_key = normalize_vehicle_plate('B12345')
    return ReferenceDataSnapshot(
        vehicles={
            plate_key: {
                'car_id': plate_key,
                'vehicle_plate': 'B12345',
                'entity_id': 'VIN-001',
                'car_type': 'DT-100',
                'customer_name': '宁东矿',
                'date_warranty_expire': '2026-12-31',
            }
        },
        customers={
            '宁东矿': {
                'customer_name': '宁东矿',
                'location': '宁夏-银川-灵武',
                'warehouse': '宁煤仓',
                'senior_maintenance': '张工',
                'distance_for_maintanence': 88,
            }
        },
        parts_catalog={},
        material_codes={},
        pricing={},
        inventory={},
        distance_matrix={},
        senior_skills={},
        staff_schedule={},
        history_cases=[],
        snapshot_id='test',
        source='test',
        engineer_userids={'李工': 'ligong'},
    )


def test_proposal_plan_keeps_own_cost_distance_and_business_snapshot(monkeypatch) -> None:
    monkeypatch.setattr(delta_processor, 'find_internal_user', lambda _settings, _userid: None)
    monkeypatch.setattr(delta_processor, 'find_internal_user_by_name', lambda _settings, _name, role=None: None)
    generator = DeltaPlanGenerator(_settings())

    plan = generator._proposal_to_plan(
        plan_code='A',
        label='最快响应方案',
        proposal_name='fastest_response',
        proposal={
            'station': '宁煤仓',
            'scheduled_date': '2026-06-25',
            'staff': '李工',
            'distance': 88,
            'total_cost': 1234.5,
            'total_profit': 456.7,
            'response_days': 1,
        },
        analysis={
            'request_info': {'car_id': normalize_vehicle_plate('B12345')},
            'confirmed_issue': '转向异响',
            'repair_plan': '检查转向油管并更换密封件',
            'spare_required': {'MAT001': {'name': '密封件', 'quantity': 2, 'warehouse': '宁煤仓'}},
        },
        order={},
        selected=True,
        snapshot=_snapshot(),
    )

    assert plan['delta_proposal']['total_cost'] == 1234.5
    assert plan['delta_proposal']['distance'] == 88
    assert plan['business_snapshot']['vehicle']['entity_id'] == 'VIN-001'
    assert plan['business_snapshot']['customer']['senior_maintenance'] == '张工'
    assert plan['scheduled_at'] == '2026-06-25 上午'
    assert plan['scheduled_date'] == '2026-06-25'
    assert plan['schedule_window'] == '上午'
    assert plan['engineer_cost_breakdown']['included_in_quote'] is False
    assert '维修方案' in plan['task_content']
    assert '距离/时间成本' in plan['task_content']
    assert '更换密封件新件' in plan['task_content']
    assert '推荐理由' not in plan['task_content']
    assert '出发点' not in plan['task_content']
    assert '故障确认' not in plan['task_content']
    assert '思考过程' not in plan['task_content']
    assert '测试验收' not in plan['task_content']
    assert '交付要求' not in plan['task_content']


def test_reasoning_like_llm_task_content_is_rejected(monkeypatch) -> None:
    monkeypatch.setattr(delta_processor, 'find_internal_user', lambda _settings, _userid: None)
    monkeypatch.setattr(delta_processor, 'find_internal_user_by_name', lambda _settings, _name, role=None: None)
    generator = DeltaPlanGenerator(_settings())
    monkeypatch.setattr(
        generator,
        '_complete_text_json',
        lambda **_kwargs: {
            'title': '方案A：最快响应方案',
            'summary': '最快到场处理。',
            'task_content': '思考过程：我会先比较距离和价格，然后再决定。',
        },
    )

    plan = generator._proposal_to_plan(
        plan_code='A',
        label='最快响应方案',
        proposal_name='fastest_response',
        proposal={'station': '宁煤仓', 'scheduled_date': '2026-06-25', 'staff': '李工'},
        analysis={'request_info': {'car_id': normalize_vehicle_plate('B12345')}, 'confirmed_issue': '转向异响'},
        order={},
        selected=False,
        snapshot=_snapshot(),
    )

    assert '思考过程' not in plan['task_content']
    assert '维修方案' in plan['task_content']
    assert '更换故障部件新件' in plan['task_content']
    assert '故障确认' not in plan['task_content']


def test_proposal_engineering_filters_llm_added_spares_and_keeps_facts(monkeypatch) -> None:
    monkeypatch.setattr(delta_processor, 'find_internal_user', lambda _settings, _userid: None)
    monkeypatch.setattr(delta_processor, 'find_internal_user_by_name', lambda _settings, _name, role=None: None)
    generator = DeltaPlanGenerator(_settings())

    def fake_complete(*, task, **_kwargs):
        if task == 'repair_proposal_engineering':
            return {
                'summary': '先确认转向异响，再按既有备件清单处理。',
                'task_content': {
                    'preparation': ['核对车辆和矿点信息。'],
                    'safety_isolation': ['到场后先完成断电和作业警戒。'],
                    'diagnosis_steps': ['检查转向油管、接头和异响位置。'],
                    'repair_steps': ['更换已匹配密封件并复查紧固状态。'],
                    'test_and_acceptance': ['完成静态检查和低速转向测试。'],
                    'handover_requirements': ['回填实际更换物料和测试结果。'],
                },
                'spares': [{'spare_code': 'FAKE-001', 'name': '模型新增物料'}],
                'risk_control': [{'risk': '现场现象不一致', 'control_measure': '先诊断确认后再更换。'}],
                'review_flags': [],
                'selection_reason': '最快响应优先恢复运行。',
            }
        return {}

    monkeypatch.setattr(generator, '_complete_text_json', fake_complete)

    plan = generator._proposal_to_plan(
        plan_code='A',
        label='最快响应方案',
        proposal_name='fastest_response',
        proposal={
            'station': '宁煤仓',
            'scheduled_date': '2026-06-25',
            'staff': '李工',
            'distance': 88,
            'total_cost': 123.4,
            'total_revenue': 300,
            'total_profit': 176.6,
            'material_price_status': 'priced',
        },
        analysis={
            'request_info': {'car_id': normalize_vehicle_plate('B12345')},
            'confirmed_issue': '转向异响',
            'issue_type': '转向',
            'repair_plan': '检查转向油管并更换密封件',
            'spare_required': {
                'MAT001': {
                    'name': '密封件',
                    'quantity': 2,
                    'warehouse': '宁煤仓',
                    'pricing_info': {'unit_cost': 10, 'labor_cost': 20, 'total_price': 150},
                }
            },
        },
        order={},
        selected=True,
        snapshot=_snapshot(),
    )

    engineering = plan['proposal_engineering']
    assert plan['delta_proposal']['total_cost'] == 123.4
    assert plan['delta_proposal']['distance'] == 88
    assert [item['spare_code'] for item in engineering['spares']] == ['MAT001']
    assert any('FAKE-001' in item for item in engineering['review_flags'])
    assert engineering['generated_by'] == 'llm_guarded'
    assert 'FAKE-001' not in plan['task_content']
    assert '低速转向测试' not in plan['task_content']
    assert '故障确认' not in plan['task_content']
    assert '维修方案' in plan['task_content']
    assert '更换密封件新件' in plan['task_content']


def test_proposal_engineering_falls_back_without_llm(monkeypatch) -> None:
    monkeypatch.setattr(delta_processor, 'find_internal_user', lambda _settings, _userid: None)
    monkeypatch.setattr(delta_processor, 'find_internal_user_by_name', lambda _settings, _name, role=None: None)
    generator = DeltaPlanGenerator(_settings())

    plan = generator._proposal_to_plan(
        plan_code='B',
        label='最低成本方案',
        proposal_name='cost_optimized',
        proposal={'station': '宁煤仓', 'scheduled_date': '2026-06-25', 'staff': '李工', 'distance': 88},
        analysis={
            'request_info': {'car_id': normalize_vehicle_plate('B12345')},
            'confirmed_issue': '转向异响',
            'issue_type': '转向',
            'repair_plan': '检查转向油管并更换密封件',
        },
        order={},
        selected=False,
        snapshot=_snapshot(),
    )

    assert plan['proposal_engineering']['generated_by'] == 'deterministic_fallback'
    assert '维修方案' in plan['task_content']
    assert '维修密封件损坏零件，恢复转向功能' in plan['task_content']
    assert '测试验收' not in plan['task_content']
    assert '交付要求' not in plan['task_content']


def test_fastest_and_lowest_cost_strategy_text_are_distinct(monkeypatch) -> None:
    monkeypatch.setattr(delta_processor, 'find_internal_user', lambda _settings, _userid: None)
    monkeypatch.setattr(delta_processor, 'find_internal_user_by_name', lambda _settings, _name, role=None: None)
    generator = DeltaPlanGenerator(_settings())

    fastest = generator._proposal_to_plan(
        plan_code='A',
        label='最快响应方案',
        proposal_name='fastest_response',
        proposal={'station': '宁煤仓', 'scheduled_date': '2026-06-25', 'staff': '李工'},
        analysis={'request_info': {'car_id': normalize_vehicle_plate('B12345')}, 'repair_plan': '更换玻璃升降器总成'},
        order={},
        selected=False,
        snapshot=_snapshot(),
    )
    cheapest = generator._proposal_to_plan(
        plan_code='B',
        label='最低成本方案',
        proposal_name='cost_optimized',
        proposal={'station': '宁煤仓', 'scheduled_at': '2026-06-25 14:00:00', 'staff': '李工'},
        analysis={'request_info': {'car_id': normalize_vehicle_plate('B12345')}, 'repair_plan': '检修玻璃升降器开关和线束'},
        order={},
        selected=False,
        snapshot=_snapshot(),
    )

    assert '更换玻璃升降器新件，恢复车门玻璃升降功能' in fastest['task_content']
    assert '维修玻璃升降器开关和线束损坏零件，恢复车门玻璃升降功能' in cheapest['task_content']
    assert cheapest['scheduled_at'] == '2026-06-25 下午'


def test_lowest_cost_plan_does_not_adopt_whole_component_replacement(monkeypatch) -> None:
    monkeypatch.setattr(delta_processor, 'find_internal_user', lambda _settings, _userid: None)
    monkeypatch.setattr(delta_processor, 'find_internal_user_by_name', lambda _settings, _name, role=None: None)
    generator = DeltaPlanGenerator(_settings())

    def fake_complete(*, task, **_kwargs):
        if task == 'repair_proposal_engineering':
            return {
                'summary': '低成本处理。',
                'task_content': {
                    'repair_steps': ['拆检后更换整套玻璃升降器总成，并完成测试。'],
                    'test_and_acceptance': ['完成静态测试。'],
                },
                'risk_control': [],
                'review_flags': [],
                'selection_reason': '低成本优先。',
            }
        return {}

    monkeypatch.setattr(generator, '_complete_text_json', fake_complete)

    plan = generator._proposal_to_plan(
        plan_code='B',
        label='最低成本方案',
        proposal_name='cost_optimized',
        proposal={'station': '宁煤仓', 'scheduled_date': '2026-06-25', 'staff': '李工'},
        analysis={'request_info': {'car_id': normalize_vehicle_plate('B12345')}, 'repair_plan': '更换玻璃升降器总成'},
        order={},
        selected=False,
        snapshot=_snapshot(),
    )

    assert '维修玻璃升降器损坏零件，保留总成件作为复核上限' in plan['task_content']
    assert '拆检后更换整套玻璃升降器总成' not in plan['task_content']

    plan_from_plain_replacement = generator._proposal_to_plan(
        plan_code='B',
        label='最低成本方案',
        proposal_name='cost_optimized',
        proposal={'station': '宁煤仓', 'scheduled_date': '2026-06-25', 'staff': '李工'},
        analysis={'request_info': {'car_id': normalize_vehicle_plate('B12345')}, 'repair_plan': '更换玻璃升降器'},
        order={},
        selected=False,
        snapshot=_snapshot(),
    )
    assert '维修玻璃升降器损坏零件，恢复车门玻璃升降功能' in plan_from_plain_replacement['task_content']
    assert '更换玻璃升降器总成' not in plan_from_plain_replacement['task_content']





