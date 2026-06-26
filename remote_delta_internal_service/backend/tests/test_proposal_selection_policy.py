from __future__ import annotations

from delta_customer_request.config import ServiceConfig
from delta_customer_request.core.proposals.builder import FASTEST_PROPOSAL_KEY, VALUE_PROPOSAL_KEY
from delta_customer_request.service import _select_proposal_name


def test_selects_fastest_for_service_suspension() -> None:
    assert (
        _select_proposal_name(
            {
                'request_info': {'service_suspension': True},
                'emergency_grade': 3,
                'importance_grade': 2,
                'proposals': {VALUE_PROPOSAL_KEY: {'dispatch_status': 'ready_to_dispatch'}},
            },
            ServiceConfig(),
        )
        == FASTEST_PROPOSAL_KEY
    )


def test_selects_fastest_for_safety_risk_text() -> None:
    assert (
        _select_proposal_name(
            {
                'confirmed_issue': '制动安全风险，需要现场确认',
                'emergency_grade': 3,
                'importance_grade': 2,
                'proposals': {VALUE_PROPOSAL_KEY: {'dispatch_status': 'ready_to_dispatch'}},
            },
            ServiceConfig(),
        )
        == FASTEST_PROPOSAL_KEY
    )


def test_selects_mine_owner_only_for_relationship_case_when_available() -> None:
    assert (
        _select_proposal_name(
            {
                'customer_sensitive': True,
                'emergency_grade': 3,
                'importance_grade': 2,
                'proposals': {VALUE_PROPOSAL_KEY: {'dispatch_status': 'ready_to_dispatch'}},
            },
            ServiceConfig(),
        )
        == VALUE_PROPOSAL_KEY
    )


def test_relationship_case_falls_back_when_mine_owner_needs_review() -> None:
    assert (
        _select_proposal_name(
            {
                'customer_sensitive': True,
                'emergency_grade': 3,
                'importance_grade': 2,
                'proposals': {VALUE_PROPOSAL_KEY: {'dispatch_status': 'needs_review'}},
            },
            ServiceConfig(),
        )
        == 'cost_optimized'
    )
