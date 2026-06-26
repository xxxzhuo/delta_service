"""Unit tests for customer-safe and Ops-facing processor result views."""

from __future__ import annotations

from app.services.processing_views import build_customer_progress, build_processing_view


def test_completed_processing_view_exposes_order_ready_sections() -> None:
    view = build_processing_view(
        {
            'processor_status': 'completed',
            'data_snapshot_id': 'excel:test',
            'analysis': {
                'confirmed_issue': '转向节臂断',
                'repair_plan': '更换转向节臂',
                'issue_type': '机械',
                'emergency_grade': 5,
                'importance_grade': 6,
                'spare_required': {'P1': {'name': '转向节臂', 'quantity': 1, 'warehouse': '大柳塔'}},
                'similar_cases': [
                    {
                        'request_id': 'KHFK-001',
                        'issue_type': '机械',
                        'spares': [{'name': '转向节臂', 'code': 'P1', 'quantity': 1}],
                    }
                ],
                'open_stage_trace': {
                    'history_retrieval_mode': 'local_model_llm',
                    'history_retrieval_provider': 'textual',
                    'history_similarity_scale': 'semantic_search_with_optional_rerank',
                    'issue_analysis_mode': 'local_model_llm',
                    'issue_seed_provider': 'deterministic',
                    'issue_refinement_provider': 'fake',
                    'issue_llm_model': 'qwen3.7',
                    'material_matching_mode': 'textual_llm',
                    'material_candidate_provider': 'textual_rule',
                    'material_disambiguation_provider': 'fake',
                    'material_llm_model': 'qwen3.7',
                },
                'proposals': {
                    'cost_optimized': {'station': '大柳塔仓', 'scheduled_date': '2026-06-02', 'staff': '近工', 'total_cost': 10, 'total_profit': 20},
                    'fastest_response': {'station': '宁煤仓', 'scheduled_date': '2026-06-01', 'staff': '快工', 'total_cost': 12, 'total_profit': 18},
                    'fatest_response': {'station': '宁煤仓', 'scheduled_date': '2026-06-01', 'staff': '快工', 'total_cost': 12, 'total_profit': 18},
                    'original_assignee': {'station': '乌海', 'scheduled_date': '2026-06-03', 'staff': '原负责人', 'total_cost': 11, 'total_profit': 19},
                },
            },
            'result': {'status': 'completed'},
        }
    )

    assert view['display_kind'] == 'order_ready'
    assert view['customer_status_text'] == '待处理'
    assert [section['type'] for section in view['sections']] == ['issue', 'open_stage_trace', 'similar_cases', 'spares', 'proposals']
    open_stage_trace = next(section for section in view['sections'] if section['type'] == 'open_stage_trace')
    assert open_stage_trace['items'] == [
        {'label': '历史检索模式', 'value': 'local_model_llm'},
        {'label': '历史检索 Provider', 'value': 'textual'},
        {'label': '历史相似度尺度', 'value': 'semantic_search_with_optional_rerank'},
        {'label': '故障分析模式', 'value': 'local_model_llm'},
        {'label': '故障初始分析', 'value': 'deterministic'},
        {'label': '故障修正 Provider', 'value': 'fake'},
        {'label': '故障 LLM 模型', 'value': 'qwen3.7'},
        {'label': '物料匹配模式', 'value': 'textual_llm'},
        {'label': '物料候选 Provider', 'value': 'textual_rule'},
        {'label': '物料消歧 Provider', 'value': 'fake'},
        {'label': '物料 LLM 模型', 'value': 'qwen3.7'},
    ]
    similar_cases = next(section for section in view['sections'] if section['type'] == 'similar_cases')
    assert similar_cases['items'][0]['申请单号'] == 'KHFK-001'
    assert similar_cases['items'][0]['问题类型'] == '机械'
    assert similar_cases['items'][0]['历史配料'] == '转向节臂(P1) x1'
    proposals = next(section for section in view['sections'] if section['type'] == 'proposals')
    assert [item['label'] for item in proposals['items']] == ['最低成本', '最快响应', '原负责人']


def test_human_fallback_processing_view_shows_material_review() -> None:
    view = build_processing_view(
        {
            'processor_status': 'human_fallback',
            'warnings': ['No pricing row found for spare `P-1`; zero-valued pricing was emitted.'],
            'human_fallback': {
                'confirmed_issue': '未知异响',
                'repair_plan': '人工确认物料',
                'manual_review_reasons': [
                    {'code': 'SPARE_UNKNOWN', 'message': '未知物料需要人工确认', 'details': {'material': 'UNKNOWN'}},
                ],
                'similar_cases': [{'request_id': 'KHFK-002', 'issue_type': '液压', 'spares': []}],
                'history_evidence_summary': {
                    'supporting_cases': [{'request_id': 'KHFK-002', 'issue_type': '液压', 'similarity': 0.8, 'spares': []}],
                    'weak_cases': [{'request_id': 'KHFK-WEAK', 'issue_type': '机械', 'similarity': 0.2, 'spares': []}],
                    'conflicting_cases': [{'request_id': 'KHFK-RIGHT', 'issue_type': '机械', 'similarity': 0.18, 'spares': []}],
                },
                'spare_unknown': {'UNKNOWN': {'name': '未知备件'}},
                'open_stage_trace': {'history_retrieval_mode': 'local_model', 'history_retrieval_provider': 'textual'},
                'spare_match_review': [
                    {
                        'history_name': '减震器组件',
                        'history_code': 'XS-Z-2901-00048-00-5',
                        'status': 'matched_code_map_missing',
                        'reason': '车型物料表已找到候选物料，但编码未能在一料多码.xlsx 中匹配新旧编码',
                        'selected_candidate': {
                            'parts_name': '减震器组件一',
                            'parts_code': 'XS-Z-2905-00055-00-5',
                            'score': 0.92,
                            'material_code_found': False,
                        },
                        'llm_candidate_review': {
                            'selected_candidate_id': '1',
                            'recommended_candidate': {
                                'parts_name': '减震器组件 规格:2901-00048',
                                'parts_code': 'XS-Z-2901-00048-00-5',
                            },
                            'needs_review': True,
                            'reason': '规格更直接',
                        },
                        'candidates': [
                            {'parts_name': '减震器组件一', 'parts_code': 'XS-Z-2905-00055-00-5', 'score': 0.92},
                            {'parts_name': '减震器组件 规格:2901-00048', 'parts_code': 'XS-Z-2901-00048-00-5', 'score': 0.6594},
                        ],
                    }
                ],
            },
        }
    )

    assert view['display_kind'] == 'material_review'
    assert view['customer_status_text'] == '待处理，客服将联系您'
    assert [section['type'] for section in view['sections']] == [
        'issue',
        'manual_review_reasons',
        'quality_warnings',
        'open_stage_trace',
        'similar_cases',
        'history_evidence_summary',
        'material_match_review',
        'unknown_spares',
    ]
    reasons = next(section for section in view['sections'] if section['type'] == 'manual_review_reasons')
    assert reasons['items'][0]['原因'] == '未知物料需要人工确认'
    warnings = next(section for section in view['sections'] if section['type'] == 'quality_warnings')
    assert 'No pricing row found' in warnings['items'][0]['value']
    open_stage_trace = next(section for section in view['sections'] if section['type'] == 'open_stage_trace')
    assert open_stage_trace['items'][0] == {'label': '历史检索模式', 'value': 'local_model'}
    similar_cases = next(section for section in view['sections'] if section['type'] == 'similar_cases')
    assert similar_cases['items'][0]['申请单号'] == 'KHFK-002'
    material_review = next(section for section in view['sections'] if section['type'] == 'material_match_review')
    assert material_review['items'][0]['历史物料'] == '减震器组件'
    assert material_review['items'][0]['当前车型表命中'] == '减震器组件一'
    assert material_review['items'][0]['当前物料编码'] == 'XS-Z-2905-00055-00-5'
    assert material_review['items'][0]['LLM推荐物料'] == '减震器组件 规格:2901-00048'
    assert material_review['items'][0]['LLM推荐编码'] == 'XS-Z-2901-00048-00-5'
    assert material_review['items'][0]['一料多码'] == '缺失'
    assert 'XS-Z-2901-00048-00-5' in material_review['items'][0]['候选项']
    evidence = next(section for section in view['sections'] if section['type'] == 'history_evidence_summary')
    assert [item['证据类型'] for item in evidence['items']] == ['支持案例', '弱相关案例', '冲突案例']


def test_waiting_spare_processing_view_exposes_reprocess_plan() -> None:
    view = build_processing_view(
        {
            'processor_status': 'waiting_spare',
            'data_snapshot_id': 'excel:test:old',
            'warnings': ['No distance row found for customer location `未知` and warehouse `大柳塔`.'],
            'waiting_spare': {
                'estimated_reorder_days': '15-45',
                'pending_spare_reasons': ['库存不足'],
                'manual_review_reasons': [{'code': 'SPARE_STOCK_PENDING', 'message': '库存不足，等待补货'}],
                'spare_required': {'P1': {'name': '轮胎', 'quantity': 1}},
            },
        }
    )

    assert view['display_kind'] == 'waiting_spare'
    assert view['customer_status_text'] == '备件准备中'
    assert any(section['type'] == 'manual_review_reasons' for section in view['sections'])
    assert any(section['type'] == 'quality_warnings' for section in view['sections'])
    assert any(action['code'] == 'manual_reprocess' for action in view['actions'])


def test_failed_processing_view_classifies_error_actions() -> None:
    view = build_processing_view(
        {
            'processor_status': 'failed',
            'warnings': ['History semantic retrieval failed; fell back to textual rank.'],
            'errors': [
                {
                    'code': 'VEHICLE_NOT_FOUND',
                    'stage': 'vehicle_lookup',
                    'user_message': '未找到车辆',
                    'retryable': False,
                    'requires_human_review': True,
                    'details': {'car_id': '不存在车辆001', 'manual_review_reasons': ['检查一车一档']},
                }
            ],
        }
    )

    assert view['display_kind'] == 'error'
    assert view['summary'] == '未找到车辆'
    assert view['actions'] == [{'code': 'mark_manual_review', 'label': '转人工处理'}]
    error = next(section for section in view['sections'] if section['type'] == 'error')
    assert {'label': '详情', 'value': {'car_id': '不存在车辆001', 'manual_review_reasons': ['检查一车一档']}} in error['items']
    assert any(section['type'] == 'quality_warnings' for section in view['sections'])


def test_customer_progress_hides_internal_processing_details() -> None:
    progress = build_customer_progress(
        {'status': 'WAITING_SPARE'},
        [],
        {'customer_status_text': '备件准备中'},
    )

    assert progress == {
        'status_text': '备件准备中',
        'engineer_name': '',
        'scheduled_at': '',
        'completed_at': '',
        'contact_button_text': '联系客服',
        'show_contact_button': True,
    }
