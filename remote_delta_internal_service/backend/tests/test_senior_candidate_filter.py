from __future__ import annotations

from delta_customer_request.core.staffing.senior_candidates import build_senior_candidates


def test_preferred_engineer_must_be_an_active_skill_candidate() -> None:
    candidates = build_senior_candidates(
        issue_type="机械",
        customer_info={"customer_name": "客户A", "senior_maintenance": "离职大工"},
        senior_skills={"在职大工": {"机械": True}},
        staff_schedule={"在职大工": {"available_date": "2026-06-23"}},
        customers={},
        distance_matrix={},
    )

    assert "离职大工" not in candidates
    assert "在职大工" in candidates
