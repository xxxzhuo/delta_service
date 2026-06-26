from __future__ import annotations

from types import SimpleNamespace

from app.services import delta_processor
from app.services.delta_processor import DeltaPlanGenerator
from delta_customer_request.config import WorkflowConfig
from delta_customer_request.core.material.spare_matcher import match_spares
from delta_customer_request.core.proposals.builder import build_proposals
from delta_customer_request.core.proposals.financials import proposal_financials
from delta_customer_request.core.schemas import ArtifactManifest
from delta_customer_request.reference_data.models import ReferenceDataSnapshot


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        delta_processor=SimpleNamespace(
            llm=SimpleNamespace(provider='none', base_url='', api_key='', timeout_seconds=1),
            proposal_policy=SimpleNamespace(travel_cost_per_km=1.5),
        )
    )


def test_financials_add_base_service_fee_and_extra_distance_charge() -> None:
    cost, profit = proposal_financials(
        distance=120,
        travel_cost_per_km=1.5,
        distance_included_km=100,
        spares={
            'P001': {
                'quantity': 2,
                'pricing_info': {
                    'unit_cost': 37.17,
                    'labor_cost': 50,
                    'total_price': 340,
                    'base_service_fee': 1000,
                    'distance_included_km': 100,
                    'distance_extra_fee_per_km': 1.5,
                },
            }
        },
    )

    assert cost == 174.34
    assert profit == 1535.66


def test_build_proposals_uses_customer_reference_distance_not_candidate_distance() -> None:
    proposals = build_proposals(
        request_date='2026-06-25',
        customer_info={'warehouse': '大柳塔仓', 'distance_for_maintanence': 3.0},
        analysis={
            'spare_required': {
                'P001': {
                    'quantity': 2,
                    'pricing_info': {'unit_cost': 37.17, 'labor_cost': 50, 'total_price': 340, 'base_service_fee': 1000},
                }
            },
            'senior_maintenance_candidates': {
                '刘园': {'available_date': '2026-06-25', 'distance': 999.0, 'station': '上湾煤矿'},
                '刘攀飞': {'available_date': '2026-06-28', 'distance': 0.0, 'station': '大柳塔仓'},
            },
        },
        config=WorkflowConfig(travel_cost_per_km=1.5),
    )

    for proposal in proposals.values():
        assert proposal['distance'] == 3.0
        assert proposal['distance_source'] == 'customer_master_reference'
        assert proposal['total_cost'] == 174.34
        assert proposal['onsite_service_fee'] == 1000.0
        assert proposal['distance_surcharge'] == 0.0
        assert proposal['travel_fee'] == 1000.0
        assert proposal['total_revenue'] == 1680.0
        assert proposal['total_profit'] == 1505.66
    assert proposals['fatest_response']['whole_component_replacement_allowed'] is True
    assert proposals['cost_optimized']['whole_component_replacement_allowed'] is False


def test_code_map_missing_material_remains_required_candidate() -> None:
    required, unknown, review_rows = match_spares(
        spare_in_history={'11BB传动轴十字节': {'code': 'XS-Z-2201-00024-00-5', 'quantity': 2}},
        parts_rows=[{'name': '11BB传动轴十字节', 'code': 'XS-Z-2201-00024-00-5', 'sheet': '11BB', 'quantity': 20}],
        material_codes={},
        config=WorkflowConfig(material_match_threshold=0.6),
        manifest=ArtifactManifest(),
        current_car_type='WLR-11BB',
        similar_cases=[],
        request_description='传动轴十字节坏',
    )

    assert unknown == {}
    assert 'XS-Z-2201-00024-00-5' in required
    assert required['XS-Z-2201-00024-00-5']['code_map_missing'] is True
    assert required['XS-Z-2201-00024-00-5']['review_required'] is True
    assert review_rows[0]['status'] == 'matched_code_map_missing'


def test_plan_text_uses_reference_distance_and_material_cost_labels(monkeypatch) -> None:
    monkeypatch.setattr(delta_processor, 'find_internal_user', lambda _settings, _userid: None)
    monkeypatch.setattr(delta_processor, 'find_internal_user_by_name', lambda _settings, _name, role=None: None)
    generator = DeltaPlanGenerator(_settings())
    snapshot = ReferenceDataSnapshot(
        vehicles={'R0530': {'car_id': 'R0530', 'vehicle_plate': 'R0530', 'customer_name': '活井煤矿'}},
        customers={'活井煤矿': {'customer_name': '活井煤矿', 'warehouse': '大柳塔仓', 'distance_for_maintanence': 3.0}},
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
        engineer_userids={},
    )

    plan = generator._proposal_to_plan(
        plan_code='A',
        label='最快响应方案',
        proposal_name='fastest_response',
        proposal={
            'station': '大柳塔仓',
            'scheduled_date': '2026-06-25',
            'staff': '刘园',
            'distance': 3.0,
            'distance_note': '客户矿点档案参考距离，不参与费用计算。',
            'total_cost': 174.34,
            'onsite_service_fee': 1000,
            'distance_surcharge': 0,
            'travel_fee': 1000,
            'total_revenue': 1680.0,
            'total_profit': 1505.66,
            'material_price_status': 'priced',
        },
        analysis={
            'request_info': {'car_id': 'R0530'},
            'confirmed_issue': '传动轴十字节损坏',
            'repair_plan': '更换传动轴十字节',
            'spare_required': {
                'XS-Z-2201-00024-00-5': {
                    'name': '11BB传动轴十字节',
                    'quantity': 2,
                    'warehouse_info': '大柳塔仓',
                    'code_map_missing': True,
                    'pricing_info': {'unit_cost': 37.17, 'labor_cost': 50, 'total_price': 340, 'base_service_fee': 1000},
                }
            },
        },
        order={},
        selected=False,
        snapshot=snapshot,
    )

    assert '物料/服务仓到矿参考距离：3.0km' in plan['task_content']
    assert '上门服务费：1000' in plan['task_content']
    assert '超距费：0' in plan['task_content']
    assert plan['quote_breakdown']['material_labor_cost'] == 174.34
    assert plan['engineer_cost_breakdown']['included_in_quote'] is False
    assert '实时驾车距离' not in plan['task_content']
    assert plan['business_snapshot']['materials'][0]['code_map_missing'] is True


def test_best_value_slot_uses_customer_responsible_engineer() -> None:
    proposals = build_proposals(
        request_date='2026-06-25',
        customer_info={
            'warehouse': '大柳塔仓',
            'distance_for_maintanence': 3.0,
            'senior_maintenance': '责任大工',
        },
        analysis={
            'spare_required': {
                'P001': {
                    'quantity': 1,
                    'pricing_info': {'unit_cost': 20, 'labor_cost': 30, 'total_price': 100},
                }
            },
            'senior_maintenance_candidates': {
                '最快大工': {'available_date': '2026-06-25', 'station': '神木站'},
                '最低成本大工': {'available_date': '2026-06-26', 'station': '大柳塔仓'},
                '责任大工': {'available_date': '2026-06-28', 'station': '矿区'},
            },
        },
        config=WorkflowConfig(travel_cost_per_km=1.5),
    )

    responsible = proposals['best_value']
    assert responsible['staff'] == '责任大工'
    assert responsible['responsible_engineer_direct'] is True
    assert responsible['proposal_role'] == 'mine_responsible_engineer'


def test_responsible_plan_title_and_task_hide_candidate_source(monkeypatch) -> None:
    monkeypatch.setattr(delta_processor, 'find_internal_user', lambda _settings, _userid: None)
    monkeypatch.setattr(delta_processor, 'find_internal_user_by_name', lambda _settings, _name, role=None: None)
    generator = DeltaPlanGenerator(_settings())
    snapshot = ReferenceDataSnapshot(
        vehicles={'R0530': {'car_id': 'R0530', 'vehicle_plate': 'R0530', 'customer_name': '活鸡兔煤矿'}},
        customers={'活鸡兔煤矿': {'customer_name': '活鸡兔煤矿', 'warehouse': '大柳塔仓', 'senior_maintenance': '责任大工'}},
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
        engineer_userids={},
    )

    plan = generator._proposal_to_plan(
        plan_code='C',
        label='矿区负责人方案',
        proposal_name='best_value',
        proposal={
            'station': '大柳塔仓',
            'scheduled_date': '2026-06-28',
            'staff': '责任大工',
            'distance': 3.0,
            'total_cost': 174.34,
            'onsite_service_fee': 1000,
            'distance_surcharge': 0,
            'travel_fee': 1000,
            'total_revenue': 1680.0,
            'total_profit': 1505.66,
            'material_price_status': 'priced',
            'responsible_engineer_direct': True,
        },
        analysis={
            'request_info': {'car_id': 'R0530'},
            'confirmed_issue': '传动轴十字节损坏',
            'repair_plan': '更换传动轴十字节',
        },
        order={},
        selected=False,
        snapshot=snapshot,
    )

    assert plan['title'] == '方案C：矿区负责人方案'
    assert '候选来源' not in plan['task_content']
    assert '矿区责任大工处理传动轴十字节故障，消除传动间隙和异响' in plan['task_content']
    assert '中工' not in plan['task_content']


