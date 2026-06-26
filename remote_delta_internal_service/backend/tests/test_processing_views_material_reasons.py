from app.services.processing_views import build_processing_view


def test_human_fallback_uses_readable_material_reason_and_keeps_evidence():
    view = build_processing_view(
        {
            'processor_status': 'human_fallback',
            'analysis': {
                'confirmed_issue': '举升无力',
                'repair_plan': '检查液压系统',
                'material_relevance_rows': [
                    {
                        'history_name': '液压泵',
                        'history_code': 'A001',
                        'source_case_id': 'KHFK001',
                        'decision': 'include_exact',
                        'confidence': 0.92,
                        'reason': '历史故障与当前故障一致',
                    }
                ],
                'spare_match_review': [
                    {
                        'history_name': '液压泵',
                        'history_code': 'A001',
                        'status': 'matched_code_map_missing',
                        'reason': 'matched_code_map_missing',
                        'selected_candidate': {
                            'parts_name': '液压泵总成',
                            'parts_code': 'P001',
                            'material_code_found': False,
                        },
                        'candidates': [{'parts_name': '液压泵总成', 'parts_code': 'P001'}],
                    }
                ],
                'manual_review_reasons': [
                    {
                        'stage': 'material_match',
                        'code': 'SPARE_UNKNOWN',
                        'message': 'matched_code_map_missing',
                    }
                ],
            },
            'human_fallback': {},
        }
    )

    assert view['summary'] == '已命中历史相关物料，当前车型物料需人工确认'
    manual_section = next(section for section in view['sections'] if section['type'] == 'manual_review_reasons')
    rendered_values = ' '.join(str(item.get('value') or item) for item in manual_section['items'])
    assert '部分历史物料与当前故障相关' in rendered_values
    assert 'SPARE_UNKNOWN' not in rendered_values
    assert 'matched_code_map_missing' not in rendered_values
    assert 'stage' not in rendered_values

    assert any(section['type'] == 'material_relevance' for section in view['sections'])
    assert any(section['type'] == 'material_match_review' for section in view['sections'])


def test_human_fallback_distinguishes_candidate_from_no_material_match():
    candidate_view = build_processing_view(
        {
            'processor_status': 'human_fallback',
            'analysis': {
                'spare_match_review': [
                    {
                        'history_name': '控制器',
                        'status': 'price_missing',
                        'selected_candidate': {'parts_name': '控制器总成', 'parts_code': 'C001'},
                    }
                ]
            },
            'human_fallback': {},
        }
    )
    assert candidate_view['summary'] == '已命中候选物料，编码/价格/库存需人工确认'

    empty_view = build_processing_view(
        {
            'processor_status': 'human_fallback',
            'analysis': {},
            'human_fallback': {},
        }
    )
    assert empty_view['summary'] == '未匹配到可用物料'
