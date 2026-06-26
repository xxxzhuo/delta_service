"""Unit tests for the Delta processor host adapter.

The full Excel-backed workflow is covered by integration tests. These unit tests
pin the lightweight mapping code that connects a persisted repair request to the
vendored service contract, because a bad field mapping would make every real
worker run fail before business logic starts.
"""

from __future__ import annotations

from datetime import datetime

from app.core.config import (
    DeltaProcessorHistoryRetrievalStageSettings,
    DeltaProcessorIssueAnalysisStageSettings,
    DeltaProcessorMaterialMatchingStageSettings,
    DeltaProcessorOpenAnalysisSettings,
    get_settings,
)
from app.services.delta_processor import DeltaPlanGenerator, build_delta_request_payload, build_delta_service_config


def test_build_delta_request_payload_combines_host_fields() -> None:
    payload = build_delta_request_payload(
        {
            'request_no': 'REQ-123',
            'created_at': datetime(2026, 5, 31, 9, 30),
            'vehicle_plate': ' 青.k dc015 ',
            'customer_name': '青龙寺煤矿',
            'location': '陕西省榆林市',
            'problem_type': '转向故障',
            'problem_desc': '弯臂断裂',
            'service_suspension': True,
        }
    )

    assert payload['request_id'] == 'REQ-123'
    assert payload['request_date'] == '2026-05-31'
    assert payload['car_id'] == '青KDC015'
    assert payload['service_suspension'] is True
    assert '问题类型：转向故障' in payload['description']
    assert '问题描述：弯臂断裂' in payload['description']
    assert '报修地点：陕西省榆林市' in payload['description']


def test_build_delta_service_config_uses_host_settings(client) -> None:
    settings = get_settings()
    settings.delta_processor.matching.material_match_threshold = 0.42
    settings.delta_processor.proposal_policy.travel_cost_per_km = 2.5

    config = build_delta_service_config(settings)

    assert config.matching.material_match_threshold == 0.42
    assert config.proposal_policy.travel_cost_per_km == 2.5


def test_build_delta_service_config_maps_explicit_open_stage_modes(client) -> None:
    settings = get_settings()
    settings.delta_processor.open_analysis = DeltaProcessorOpenAnalysisSettings(
        history_retrieval=DeltaProcessorHistoryRetrievalStageSettings(mode='local_model_llm'),
        issue_analysis=DeltaProcessorIssueAnalysisStageSettings(mode='llm_only'),
        material_matching=DeltaProcessorMaterialMatchingStageSettings(mode='textual_llm'),
    )

    config = build_delta_service_config(settings)
    open_analysis = config.open_analysis

    assert open_analysis.history_retrieval.mode == 'local_model_llm'
    assert open_analysis.issue_analysis.mode == 'llm_only'
    assert open_analysis.material_matching.mode == 'textual_llm'


def test_delta_plan_specs_include_original_assignee_and_remove_alias_duplicates() -> None:
    """Review plan codes should cover every distinct Delta proposal once."""

    specs = DeltaPlanGenerator._proposal_plan_specs(
        {
            'cost_optimized': {'staff': '近工', 'station': '大柳塔'},
            'fastest_response': {'staff': '快工', 'station': '宁煤仓'},
            'fatest_response': {'staff': '快工', 'station': '宁煤仓'},
            'original_assignee': {'staff': '原负责人', 'station': '乌海'},
        }
    )

    assert specs == [
        ('A', '最低成本方案', 'cost_optimized'),
        ('B', '最快响应方案', 'fastest_response'),
        ('C', '原负责人方案', 'original_assignee'),
    ]


def test_manual_plan_includes_structured_review_reasons_and_warnings(client) -> None:
    """Dispatcher placeholder plans should explain why automation stopped."""

    plan = DeltaPlanGenerator(get_settings())._manual_plan(
        'A',
        {
            'status': 'human_fallback',
            'warnings': ['No pricing row found for spare `P-1`; zero-valued pricing was emitted.'],
            'human_fallback': {
                'confirmed_issue': '左下摆臂球头磨损',
                'repair_plan': '请确认物料',
                'manual_review_reasons': [
                    {'code': 'SPARE_UNKNOWN', 'message': '未知物料需要人工确认', 'details': {'material': '减震器组件'}},
                ],
                'spare_unknown': {'P-1': {'name': '减震器组件', 'quantity': 1}},
            },
        },
        '物料无法自动匹配，需要人工确认后派工',
    )

    assert '人工原因：SPARE_UNKNOWN - 未知物料需要人工确认' in plan['task_content']
    assert '兜底警告：No pricing row found' in plan['task_content']
    assert '未知物料：减震器组件(P-1)' in plan['task_content']
