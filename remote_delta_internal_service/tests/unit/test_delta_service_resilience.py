"""Service-boundary resilience tests for Delta request processing.

These tests exercise failure modes that only appear after multiple Delta stages
are composed together. Stage-level tests prove the individual matchers work;
this file pins the service response envelope so the host backend can route data
gaps into dispatcher review instead of dropping them as generic failures.
"""

from __future__ import annotations

from typing import Any

import pytest

from delta_customer_request.config import ServiceConfig
from delta_customer_request.core.open_stages.issue import IssueStageResult
from delta_customer_request.reference_data.models import ReferenceDataSnapshot
from delta_customer_request.service import process_customer_request


def _minimal_snapshot() -> ReferenceDataSnapshot:
    """Return a tiny but valid snapshot for service-boundary tests."""

    return ReferenceDataSnapshot(
        vehicles={"青KTEST1": {"customer_name": "测试矿", "car_type": "WLR-5", "entity_id": "VIN-TEST"}},
        customers={"测试矿": {"warehouse": "大柳塔", "location": "陕西省-榆林市-神木市", "distance_for_maintanence": 12}},
        parts_catalog={"5人车随车备件清单": [{"code": "P-1", "name": "测试备件", "quantity": 1, "sheet": "5人车随车备件清单"}]},
        material_codes={},
        pricing={},
        inventory={},
        distance_matrix={},
        senior_skills={},
        staff_schedule={},
        history_cases=[],
        snapshot_id="unit:snapshot",
        source="unit",
    )


def test_senior_dispatch_without_candidates_returns_reviewable_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """No senior candidates should be a business data gap, not an unexpected crash."""

    def _senior_required_issue_stage(*_args: Any, **_kwargs: Any) -> IssueStageResult:
        return IssueStageResult(
            analysis={
                "emregency_grade": 10,
                "importance_grade": 8,
                "confirmed_issue": "大工故障",
                "issue_type": "机械",
                "repair_plan": "需要大工确认",
                "senior_required": True,
                "spare_in_history": {},
            },
            trace={"issue_analysis_mode": "unit"},
        )

    monkeypatch.setattr("delta_customer_request.service.run_issue_stage", _senior_required_issue_stage)

    result = process_customer_request(
        request={
            "request_id": "REQ-SENIOR-NO-CANDIDATE",
            "request_date": "2026-06-08",
            "car_id": "青KTEST1",
            "description": "需要大工处理但无候选",
            "service_suspension": True,
        },
        reference_data=_minimal_snapshot(),
        config=ServiceConfig(),
    )

    payload = result.to_dict()
    assert payload["status"] == "failed"
    assert payload["errors"][0]["code"] == "SENIOR_CANDIDATE_NOT_FOUND"
    assert payload["errors"][0]["requires_human_review"] is True
    assert payload["errors"][0]["details"]["senior_required"] is True
    assert payload["errors"][0]["details"]["manual_review_reasons"]

