"""Unit tests for Delta proposal generation used by dispatcher review.

The backend vendors `delta_customer_request` and turns its proposal dictionary
into selectable review plans. These tests pin the statement_1 rules that matter
to that boundary: non-senior requests have a single proposal, senior requests may
add an original-assignee option, and duplicate technicians are collapsed before
the Ops UI sees them.
"""

from __future__ import annotations

from delta_customer_request.core.config import WorkflowConfig
from delta_customer_request.core.proposals.builder import (
    FASTEST_PROPOSAL_KEY,
    ORIGINAL_ASSIGNEE_PROPOSAL_KEY,
    build_proposals,
)


def test_proposals_include_original_assignee_when_distinct_senior_candidate() -> None:
    """Senior dispatch should expose cost, fastest, and original-assignee options."""

    proposals = build_proposals(
        request_date='2026-04-25',
        customer_info={'warehouse': '深圳仓', 'distance_for_maintanence': 999, 'senior_maintenance': '原负责人'},
        analysis={
            'senior_required': True,
            'spare_required': {},
            'senior_maintenance_candidates': {
                '近工': {'available_date': '2026-04-28', 'distance': 10, 'station': '大柳塔'},
                '快工': {'available_date': '2026-04-26', 'distance': 100, 'station': '宁煤仓'},
                '原负责人': {'available_date': '2026-04-27', 'distance': 50, 'station': '乌海'},
            },
        },
        config=WorkflowConfig(travel_cost_per_km=1.5),
    )

    assert list(proposals) == ['cost_optimized', FASTEST_PROPOSAL_KEY, ORIGINAL_ASSIGNEE_PROPOSAL_KEY]
    assert proposals['cost_optimized']['staff'] == '近工'
    assert proposals[FASTEST_PROPOSAL_KEY]['staff'] == '快工'
    assert proposals[ORIGINAL_ASSIGNEE_PROPOSAL_KEY]['staff'] == '原负责人'


def test_proposals_deduplicate_same_senior_and_keep_non_senior_single() -> None:
    """Equivalent proposal branches should collapse before plan-code assignment."""

    config = WorkflowConfig(travel_cost_per_km=1.5)
    non_senior = build_proposals(
        request_date='2026-04-25',
        customer_info={'warehouse': '深圳仓', 'distance_for_maintanence': 20},
        analysis={'senior_required': False, 'spare_required': {}},
        config=config,
    )
    senior = build_proposals(
        request_date='2026-04-25',
        customer_info={'warehouse': '深圳仓', 'distance_for_maintanence': 999, 'senior_maintenance': '同一人'},
        analysis={
            'senior_required': True,
            'spare_required': {},
            'senior_maintenance_candidates': {
                '同一人': {'available_date': '2026-04-26', 'distance': 10, 'station': '大柳塔'},
            },
        },
        config=config,
    )

    assert list(non_senior) == ['cost_optimized']
    assert list(senior) == ['cost_optimized']


def test_proposals_expose_distance_fallback_warnings() -> None:
    """Missing travel distance should be visible before costs reach Ops review."""

    config = WorkflowConfig(travel_cost_per_km=1.5)
    non_senior = build_proposals(
        request_date='2026-04-25',
        customer_info={'warehouse': '深圳仓'},
        analysis={'senior_required': False, 'spare_required': {}},
        config=config,
    )
    senior = build_proposals(
        request_date='2026-04-25',
        customer_info={'warehouse': '深圳仓'},
        analysis={
            'senior_required': True,
            'spare_required': {},
            'senior_maintenance_candidates': {
                '未知距离大工': {'available_date': '2026-04-26', 'distance': 'unknown', 'station': '大柳塔'},
            },
        },
        config=config,
    )

    assert 'distance_warning' in non_senior['cost_optimized']
    assert 'distance_warning' in senior['cost_optimized']
