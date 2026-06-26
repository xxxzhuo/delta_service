"""Regression tests for Delta historical matching and material evidence.

These tests exercise the vendored `delta_customer_request` package directly.
The host integration tests prove the FastAPI/worker wiring, while this file
pins the business bug that caused a generic same-vehicle ``漏油`` history row to
override a precise historical description and inject unrelated oil-seal parts.
"""

from __future__ import annotations

from pathlib import Path

from delta_customer_request.config import ServiceConfig
from delta_customer_request.core.agents.issue_analysis_stub import DeterministicIssueAnalysisAgent
from delta_customer_request.core.history.search import rank_history_cases
from delta_customer_request.core.history.similarity import similarity_score
from delta_customer_request.core.material.car_spares_cache import select_parts_sheet
from delta_customer_request.core.material.spare_matcher import match_spares
from delta_customer_request.core.observability import ArtifactManifest
from delta_customer_request.core.sources.history_cases import build_request_payload_from_history_id, load_history_cases
from delta_customer_request.models import CustomerRequest
from delta_customer_request.reference_data.excel_loader import ExcelReferenceDataProvider


REFERENCE_DATA_DIR = (
    Path(__file__).resolve().parents[4]
    / "meta-workflow-creator"
    / "cases"
    / "customer_support_Delta"
    / "inputs"
)


def test_specific_after_sales_history_beats_generic_same_vehicle_leak_row() -> None:
    """The KHFK2026022705747 precedent should win over the generic oil-seal row."""

    snapshot = ExcelReferenceDataProvider(REFERENCE_DATA_DIR, snapshot_id="history-regression").current_snapshot()
    sources = snapshot.to_sources_dict()
    request = CustomerRequest(
        request_id="REQ-LEAK-REGRESSION",
        request_date="2026-06-02",
        car_id="金R00015",
        description="左下摆臂球头磨损，减震器漏油",
        service_suspension=False,
    ).to_delta_request()
    car_info = dict(sources["vehicles"]["金R00015"])

    ranked = rank_history_cases(
        request=request,
        car_info=car_info,
        history_cases=sources["history_cases"],
        config=ServiceConfig().to_delta_workflow_config(),
        manifest=ArtifactManifest(),
    )
    analysis = DeterministicIssueAnalysisAgent().analyze(request=request, car_info=car_info, similar_cases=ranked)

    assert ranked[0]["request_id"] == "KHFK2026022705747"
    assert similarity_score(request.description, "漏油") < ServiceConfig().matching.history_similarity_threshold
    assert analysis["confirmed_issue"] == "摆臂球头磨损严重"
    assert analysis["repair_plan"] == "摆臂球头磨损严重，更换摆臂"
    assert set(analysis["spare_in_history"]) == {"减震器组件", "前悬左下摆臂组件 规格:2901-00003"}


def test_history_loader_keeps_blank_id_continuation_spare_rows() -> None:
    """Multi-line Excel material rows should remain attached to one history case."""

    target = next(item for item in load_history_cases(REFERENCE_DATA_DIR) if item["request_id"] == "KHFK2026022705747")

    assert target["spares"] == {
        "减震器组件": {"code": "XS-Z-2901-00048-00-5", "quantity": 1},
        "前悬左下摆臂组件 规格:2901-00003": {"code": "XS-Z-2901-00003-00-5", "quantity": 1},
    }


def test_build_request_payload_from_history_id_preserves_grouped_case_context() -> None:
    """Capture tools should generate frontend payloads from one grouped case id."""

    payload = build_request_payload_from_history_id(REFERENCE_DATA_DIR, "KHFK2026022705747")
    target = next(item for item in load_history_cases(REFERENCE_DATA_DIR) if item["request_id"] == "KHFK2026022705747")

    assert payload["vehicle_plate"] == target["car_id"]
    assert payload["problem_desc"] == "左下摆臂球头磨损  减振器漏油"
    assert payload["service_suspension"] is False
    assert payload["customer_name"]
    assert payload["location"]
    assert set(target["spares"]) == {"减震器组件", "前悬左下摆臂组件 规格:2901-00003"}


def test_history_loader_filters_placeholder_or_zero_quantity_spares() -> None:
    """Placeholder material rows such as `.` should not become spare evidence."""

    cases = {item["request_id"]: item for item in load_history_cases(REFERENCE_DATA_DIR)}

    assert cases["KHFK2025101104051"]["spares"] == {}
    assert cases["KHFK2025111404642"]["spares"] == {}
    assert "." not in {name for item in cases.values() for name in item["spares"]}


def test_issue_agent_does_not_merge_direction_conflicting_low_score_spares() -> None:
    """Low-score semantic neighbors with opposite left/right parts should not pollute materials."""

    request = CustomerRequest(
        request_id="REQ-DIRECTION-REGRESSION",
        request_date="2026-06-08",
        car_id="青KDZ020",
        description="左下摆臂球头磨损，减震器漏油",
        service_suspension=False,
    ).to_delta_request()
    similar_cases = [
        {
            "request_id": "PRIMARY",
            "description": "左下摆臂球头磨损  减振器漏油",
            "repair_plan": "摆臂球头磨损严重，更换摆臂",
            "issue_type": "机械",
            "similarity": 0.34,
            "spares": {
                "减震器组件": {"code": "XS-Z-2901-00048-00-5", "quantity": 1},
                "前悬左下摆臂组件 规格:2901-00003": {"code": "XS-Z-2901-00003-00-5", "quantity": 1},
            },
        },
        {
            "request_id": "RIGHT-LOW-SCORE",
            "description": "右下摆臂坏-右下摆臂（缺件）",
            "repair_plan": "摆臂坏，更换处理",
            "issue_type": "机械",
            "similarity": 0.20,
            "spares": {
                "前悬右下摆臂组件": {"code": "XS-Z-2901-00004-00-5", "quantity": 1},
            },
        },
    ]

    analysis = DeterministicIssueAnalysisAgent().analyze(request=request, car_info={}, similar_cases=similar_cases)

    assert set(analysis["spare_in_history"]) == {"减震器组件", "前悬左下摆臂组件 规格:2901-00003"}


def test_material_matching_skips_invalid_placeholder_history_spares() -> None:
    """Matcher should defensively ignore placeholder history materials."""

    snapshot = ExcelReferenceDataProvider(REFERENCE_DATA_DIR, snapshot_id="placeholder-material-regression").current_snapshot()
    sources = snapshot.to_sources_dict()
    manifest = ArtifactManifest()
    _, parts_rows = select_parts_sheet("WLR-5B(A)", sources["parts_catalog"], manifest)

    spare_required, spare_unknown, review_rows = match_spares(
        spare_in_history={".": {"code": ".", "quantity": 0}},
        parts_rows=parts_rows,
        material_codes=sources["material_codes"],
        config=ServiceConfig().to_delta_workflow_config(),
        manifest=manifest,
        current_car_type="WLR-5B(A)",
        similar_cases=[],
    )

    assert spare_required == {}
    assert spare_unknown == {}
    assert review_rows == []


def test_material_matching_reports_code_map_gaps_with_current_sheet_candidates() -> None:
    """Name-only matching should expose candidate evidence when code maps are incomplete."""

    snapshot = ExcelReferenceDataProvider(REFERENCE_DATA_DIR, snapshot_id="material-review-regression").current_snapshot()
    sources = snapshot.to_sources_dict()
    manifest = ArtifactManifest()
    sheet_name, parts_rows = select_parts_sheet("WLR-5", sources["parts_catalog"], manifest)
    history_case = next(item for item in sources["history_cases"] if item["request_id"] == "KHFK2026022705747")

    spare_required, spare_unknown, review_rows = match_spares(
        spare_in_history=history_case["spares"],
        parts_rows=parts_rows,
        material_codes=sources["material_codes"],
        config=ServiceConfig().to_delta_workflow_config(),
        manifest=manifest,
        current_car_type="WLR-5",
        similar_cases=[history_case],
    )

    assert sheet_name == "5人车随车备件清单"
    assert "XS-Z-2901-00003-00-5" in spare_required
    assert spare_required["XS-Z-2901-00003-00-5"]["match_evidence"]["parts_sheet_code"] == "XS-Z-2901-00003-00-5"
    assert "减震器组件" in spare_unknown
    assert spare_unknown["减震器组件"]["name"] == "减震器组件"
    assert spare_unknown["减震器组件"]["candidate_name"] == "减震器组件 规格:2901-00048"
    shock_review = next(item for item in review_rows if item["history_name"] == "减震器组件")
    assert shock_review["status"] == "matched_code_map_missing"
    assert shock_review["selected_candidate"]["parts_name"] == "减震器组件 规格:2901-00048"
    assert shock_review["selected_candidate"]["parts_code"] == "XS-Z-2901-00048-00-5"
    assert spare_unknown["减震器组件"]["code"] == "XS-Z-2901-00048-00-5"
    arm_review = next(item for item in review_rows if item["history_name"].startswith("前悬左下摆臂组件"))
    assert arm_review["status"] == "matched_ready"
    assert arm_review["selected_candidate"]["parts_code"] == "XS-Z-2901-00003-00-5"


def test_material_matching_uses_history_code_only_for_exact_car_type_evidence() -> None:
    """Historical codes are strong evidence only when the model matches exactly."""

    snapshot = ExcelReferenceDataProvider(REFERENCE_DATA_DIR, snapshot_id="exact-model-material-regression").current_snapshot()
    sources = snapshot.to_sources_dict()
    manifest = ArtifactManifest()
    _, parts_rows = select_parts_sheet("WLR-5B(A)", sources["parts_catalog"], manifest)
    history_case = next(item for item in sources["history_cases"] if item["request_id"] == "KHFK2026022705747")

    _, spare_unknown, review_rows = match_spares(
        spare_in_history={"减震器组件": history_case["spares"]["减震器组件"]},
        parts_rows=parts_rows,
        material_codes=sources["material_codes"],
        config=ServiceConfig().to_delta_workflow_config(),
        manifest=manifest,
        current_car_type="WLR-5B(A)",
        similar_cases=[history_case],
    )

    assert spare_unknown["减震器组件"]["code"] == "XS-Z-2901-00048-00-5"
    shock_review = review_rows[0]
    assert shock_review["status"] == "matched_code_map_missing"
    assert shock_review["selected_candidate"]["parts_code"] == "XS-Z-2901-00048-00-5"
    assert shock_review["selected_candidate"]["match_basis"] == "history_code_exact_model"
