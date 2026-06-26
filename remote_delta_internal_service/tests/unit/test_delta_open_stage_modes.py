"""Unit tests for Delta's three independently switchable open stages."""

from __future__ import annotations

import pytest

from delta_customer_request.config import (
    HistoryRetrievalStageConfig,
    IssueAnalysisStageConfig,
    LLMConfig,
    MaterialMatchingStageConfig,
    OpenAnalysisConfig,
    OpenStageMode,
    SemanticConfig,
    ServiceConfig,
)
from delta_customer_request.core.history.evidence_filter import HistoryEvidenceBuckets, bucket_history_evidence
from delta_customer_request.service import _needs_materialless_human_fallback
from delta_customer_request.core.open_stages.history import run_history_stage
from delta_customer_request.core.open_stages.issue import _issue_system_prompt, _normalize_llm_analysis, run_issue_stage
from delta_customer_request.core.open_stages.material_relevance import run_material_relevance_stage
from delta_customer_request.core.open_stages.material import _candidate_documents, _normalize_candidate_selection, run_material_stage
from delta_customer_request.core.schemas import ArtifactManifest, RequestPayload
from semantic_kernel_lite.types import SearchDocument, SearchResult


REQUEST = RequestPayload(
    request_id="REQ-UNIT",
    request_date="2026-06-08",
    car_id="青KDZ020",
    description="左下摆臂球头磨损，减震器漏油",
    service_suspension=False,
)
CAR_INFO = {"entity_id": "VIN-1", "car_type": "WLR-5", "customer_name": "测试客户"}
HISTORY_CASES = [
    {
        "request_id": "KHFK2026022705747",
        "entity_id": "VIN-1",
        "car_type": "WLR-5",
        "description": "左下摆臂球头磨损  减振器漏油",
        "issue_type": "机械",
        "repair_plan": "摆臂球头磨损严重，更换摆臂",
        "spares": {"减震器组件": {"code": "XS-Z-2901-00048-00-5", "quantity": 1}},
    },
    {
        "request_id": "RIGHT-CONFLICT",
        "entity_id": "VIN-1",
        "car_type": "WLR-5",
        "description": "右下摆臂坏",
        "issue_type": "机械",
        "repair_plan": "更换右下摆臂",
        "spares": {"前悬右下摆臂组件": {"code": "RIGHT", "quantity": 1}},
    },
    {
        "request_id": "WEAK",
        "entity_id": "VIN-2",
        "car_type": "WLR-5",
        "description": "漏油",
        "issue_type": "机械",
        "repair_plan": "检查漏油",
        "spares": {},
    },
]


def _config(
    *,
    history_mode: OpenStageMode = "textual_rule",
    issue_mode: OpenStageMode = "textual_rule",
    material_mode: OpenStageMode = "textual_rule",
) -> ServiceConfig:
    return ServiceConfig(
        open_analysis=OpenAnalysisConfig(
            history_retrieval=HistoryRetrievalStageConfig(mode=history_mode, top_k_raw=10, top_k_context=5),
            issue_analysis=IssueAnalysisStageConfig(mode=issue_mode),
            material_matching=MaterialMatchingStageConfig(mode=material_mode, ambiguity_margin=0.5),
        ),
        semantic=SemanticConfig(embedding_provider="textual", embedding_model="unit-test"),
        llm=LLMConfig(provider="fake", model="fake-json"),
    )


@pytest.mark.parametrize("mode", ["textual_rule", "local_model", "textual_llm", "local_model_llm", "llm_only"])
def test_history_stage_supports_all_modes(mode: OpenStageMode) -> None:
    result = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode=mode),
        manifest=ArtifactManifest(),
    )

    assert result.trace["history_retrieval_mode"] == mode
    assert result.evidence.supporting_cases
    assert "history_similarity_scale" in result.trace
    if mode in {"textual_llm", "local_model_llm", "llm_only"}:
        assert result.artifacts["history_llm_audit"]["provider"] == "fake"


def test_history_llm_exception_falls_back_to_ranked_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Transient LLM audit failures should not fail the whole history stage."""

    def _raise_llm_error(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise RuntimeError("simulated llm transport failure")

    monkeypatch.setattr("delta_customer_request.core.open_stages.history._llm_audit", _raise_llm_error)
    manifest = ArtifactManifest()

    result = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="textual_llm"),
        manifest=manifest,
    )

    assert result.evidence.supporting_cases
    assert result.trace["history_llm_error"]["type"] == "RuntimeError"
    assert "history_llm_audit" not in result.artifacts
    assert any("History LLM audit failed" in warning for warning in manifest.warnings)


def test_history_llm_high_confidence_selection_updates_supporting_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM history audit should affect evidence only through valid candidate ids."""

    def _select_weak_case(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {"selected_ids": ["WEAK"], "confidence": 0.92, "reason": "same symptom family", "provider": "fake", "model": "fake-json"}

    def _rank_two_cases(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [
            {**HISTORY_CASES[0], "similarity": 0.9, "same_entity": True},
            {**HISTORY_CASES[2], "similarity": 0.88, "same_entity": False},
        ]

    monkeypatch.setattr("delta_customer_request.core.open_stages.history._textual_rank", _rank_two_cases)
    monkeypatch.setattr("delta_customer_request.core.open_stages.history._llm_audit", _select_weak_case)

    result = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="textual_llm"),
        manifest=ArtifactManifest(),
    )

    assert [item["request_id"] for item in result.evidence.supporting_cases] == ["WEAK"]
    assert result.trace["history_llm_application"]["applied"] is True
    assert result.trace["history_execution_style"] == "textual_guardrail_llm_selection"


def test_history_llm_low_confidence_selection_keeps_ranked_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Low-confidence LLM history choices should stay audit-only."""

    def _low_confidence(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {"selected_ids": ["WEAK"], "confidence": 0.2, "reason": "uncertain", "provider": "fake", "model": "fake-json"}

    def _rank_two_cases(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        return [
            {**HISTORY_CASES[0], "similarity": 0.9, "same_entity": True},
            {**HISTORY_CASES[2], "similarity": 0.88, "same_entity": False},
        ]

    monkeypatch.setattr("delta_customer_request.core.open_stages.history._textual_rank", _rank_two_cases)
    monkeypatch.setattr("delta_customer_request.core.open_stages.history._llm_audit", _low_confidence)

    result = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="textual_llm"),
        manifest=ArtifactManifest(),
    )

    assert result.evidence.supporting_cases[0]["request_id"] == "KHFK2026022705747"
    assert result.trace["history_llm_application"]["applied"] is False


def test_history_local_model_exception_falls_back_to_textual_rank(monkeypatch: pytest.MonkeyPatch) -> None:
    """Embedding/search failures should degrade to the deterministic history ranker."""

    def _raise_semantic_error(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        raise RuntimeError("simulated embedding load failure")

    monkeypatch.setattr("delta_customer_request.core.open_stages.history._semantic_rank", _raise_semantic_error)
    manifest = ArtifactManifest()

    result = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="local_model"),
        manifest=manifest,
    )

    assert result.evidence.supporting_cases
    assert result.trace["history_retrieval_mode"] == "local_model"
    assert result.trace["history_retrieval_provider"] == "textual_fallback"
    assert result.trace["history_semantic_error"]["type"] == "RuntimeError"
    assert any("History semantic retrieval failed" in warning for warning in manifest.warnings)


def test_history_local_model_merges_textual_candidates_when_semantic_misses_self(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hybrid local-model retrieval should not lose exact textual precedents."""

    def _semantic_only_non_self(self: object, query: str, documents: list[SearchDocument], *, top_k: int = 5) -> list[SearchResult]:
        non_self = next(document for document in documents if document.metadata.get("request_id") == "WEAK")
        return [SearchResult(document=non_self, score=0.99, source="unit-semantic")]

    monkeypatch.setattr("delta_customer_request.core.open_stages.history.SemanticSearchPipeline.search", _semantic_only_non_self)
    manifest = ArtifactManifest()

    result = run_history_stage(
        request=RequestPayload(
            request_id=REQUEST.request_id,
            request_date=REQUEST.request_date,
            car_id=REQUEST.car_id,
            description=f"问题类型：矿车故障；问题描述：{REQUEST.description}；报修地点：青龙寺煤矿；提交客户：测试客户",
            service_suspension=REQUEST.service_suspension,
        ),
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="local_model"),
        manifest=manifest,
    )

    assert result.similar_cases[0]["request_id"] == "KHFK2026022705747"
    assert result.trace["history_similarity_scale"] == "hybrid_semantic_textual_score"
    assert any(item["request_id"] == "WEAK" for item in result.similar_cases)


def test_history_evidence_filter_marks_mirrored_parts_as_analogical_evidence() -> None:
    """Left/right mirrored parts should remain usable as limited analogy.

    Direction differences are not automatically hard negatives: a right lower
    arm case can still inform a left lower arm repair pattern.  The portfolio
    must instead explain that repair-plan experience transfers while material
    codes do not.
    """

    ranked = [
        {**HISTORY_CASES[0], "similarity": 0.9, "same_entity": True},
        {**HISTORY_CASES[1], "similarity": 0.88, "same_entity": True},
        {**HISTORY_CASES[2], "similarity": 0.4, "same_entity": False},
    ]

    buckets = bucket_history_evidence(ranked, request_description=REQUEST.description, weak_case_delta=0.1)

    assert [item["request_id"] for item in buckets.supporting_cases] == ["KHFK2026022705747", "RIGHT-CONFLICT"]
    assert buckets.conflicting_cases == []
    assert [item["request_id"] for item in buckets.weak_cases] == ["WEAK"]
    mirrored = next(item for item in buckets.case_portfolio if item["case_id"] == "RIGHT-CONFLICT")
    assert mirrored["evidence_type"] == "analogical_evidence"
    assert mirrored["relation_type"] == "mirrored_component"
    assert mirrored["transferability"]["can_transfer_repair_plan"] is True
    assert mirrored["transferability"]["can_transfer_material_codes"] is False
    assert "material_code_not_transferable" in mirrored["risk_flags"]


@pytest.mark.parametrize(
    ("description", "spares"),
    [
        ("CAN线有问题，需要更换CAN线。宁夏库房无货。", {"线缆8HD72 低速CAN通讯（T型结构）线缆": {"code": "CAN-CODE", "quantity": 1}}),
        ("下摆臂左右都坏了，偏心螺栓都更换", {"前悬右下摆臂组件": {"code": "RIGHT", "quantity": 2}, "前悬左下摆臂组件 规格:2901-00003": {"code": "LEFT", "quantity": 2}}),
        ("倒车语音不响，雨刮器连动杆断", {"维修倒车喇叭/规格:KXB12A": {"code": "HORN", "quantity": 1}, "雨刮连动杆ZJ": {"code": "WIPER", "quantity": 1}}),
        ("右后钢板断-更换右后钢板   右后钢板U型螺栓锈死需要更换（缺件）", {"后钢板弹簧": {"code": "SPRING", "quantity": 1}, "后钢板弹簧U型螺母": {"code": "NUT", "quantity": 2}}),
    ],
)
def test_exact_history_replay_remains_direct_evidence(description: str, spares: dict[str, dict[str, object]]) -> None:
    """Exact same-vehicle history replays should not lose material evidence.

    The small-sample LLM audit showed that sparse vocabulary such as CAN lines,
    rain-wiper linkage, and U-bolts could make a 1.0 self replay look merely
    contextual.  Exact replays must stay direct evidence so their historical
    material names can flow into the material matcher.
    """

    buckets = bucket_history_evidence(
        [
            {
                "request_id": "SELF",
                "entity_id": "VIN-1",
                "car_type": "WLR-5",
                "description": description,
                "repair_plan": description,
                "spares": spares,
                "similarity": 1.0,
                "same_entity": True,
                "same_type": True,
            }
        ],
        request_description=description,
    )

    assert buckets.supporting_cases[0]["evidence_type"] == "direct_evidence"
    assert buckets.supporting_cases[0]["transferability"]["can_transfer_material_names"] == "exact"
    assert buckets.case_portfolio[0]["relation_type"] == "exact_history_replay"


def test_history_stage_exposes_fault_atoms_and_case_portfolio() -> None:
    """History stage should surface the reasoning portfolio for downstream audit."""

    result = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="textual_rule"),
        manifest=ArtifactManifest(),
    )

    assert result.evidence.fault_atoms
    assert result.evidence.case_portfolio
    assert result.artifacts["history_case_portfolio"] == result.evidence.case_portfolio
    assert result.trace["history_evidence_model"] == "portfolio"


@pytest.mark.parametrize("mode", ["textual_rule", "local_model", "textual_llm", "local_model_llm", "llm_only"])
def test_issue_stage_supports_all_modes(mode: OpenStageMode) -> None:
    history = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="textual_rule"),
        manifest=ArtifactManifest(),
    )

    result = run_issue_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        evidence=history.evidence,
        config=_config(issue_mode=mode),
        manifest=ArtifactManifest(),
    )

    assert result.trace["issue_analysis_mode"] == mode
    assert result.analysis["confirmed_issue"]
    if mode in {"textual_llm", "local_model_llm", "llm_only"}:
        assert result.analysis["llm_analysis"]["provider"] == "fake"
        assert result.analysis["llm_trace"]["steps"]["decision_summary"]["repair_plan"]
    else:
        assert "llm_analysis" not in result.analysis


def test_issue_llm_exception_falls_back_to_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM issue synthesis errors should preserve deterministic analysis."""

    def _raise_llm_error(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise RuntimeError("simulated llm issue failure")

    history = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="textual_rule"),
        manifest=ArtifactManifest(),
    )
    monkeypatch.setattr("delta_customer_request.core.open_stages.issue._llm_issue_payload", _raise_llm_error)
    manifest = ArtifactManifest()

    result = run_issue_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        evidence=history.evidence,
        config=_config(issue_mode="textual_llm"),
        manifest=manifest,
    )

    assert result.analysis["confirmed_issue"]
    assert "llm_analysis" not in result.analysis
    assert result.trace["issue_llm_error"]["type"] == "RuntimeError"
    assert any("Issue LLM analysis failed" in warning for warning in manifest.warnings)


def test_issue_llm_normalization_extracts_stable_business_fields() -> None:
    """Varied model schemas should normalize before business-field merging."""

    normalized = _normalize_llm_analysis(
        {
            "fault_summary": ["左下摆臂球头磨损", "减震器漏油"],
            "recommended_repair_plan": {
                "plan": ["更换前悬左下摆臂组件", "更换减震器组件"],
            },
            "recommended_spares": [{"name": "减震器组件", "code": "XS-Z-2901-00048-00-5", "quantity": 1}],
            "confidence": 0.92,
        },
        seed={"issue_type": "机械", "confirmed_issue": "旧结论", "repair_plan": "旧方案"},
    )

    assert normalized["confirmed_issue"] == "左下摆臂球头磨损；减震器漏油"
    assert normalized["issue_type"] == "机械"
    assert normalized["repair_plan"] == "更换前悬左下摆臂组件；更换减震器组件"
    assert normalized["recommended_spares"][0]["code"] == "XS-Z-2901-00048-00-5"
    assert normalized["confidence"] == 0.92
    assert normalized["needs_review"] is False


def test_issue_analysis_uses_analogical_cases_without_copying_directional_spares() -> None:
    """Analogical history can inform repair patterns without transferring codes."""

    right_request = RequestPayload(
        request_id="REQ-RIGHT-ARM",
        request_date="2026-06-09",
        car_id="青KDZ020",
        description="右下摆臂球头磨损",
        service_suspension=False,
    )
    analogical_case = {
        **HISTORY_CASES[0],
        "request_id": "LEFT-ANALOGY",
        "description": "左下摆臂球头磨损",
        "repair_plan": "更换左下摆臂组件",
        "spares": {"前悬左下摆臂组件": {"code": "LEFT-CODE", "quantity": 1}},
        "evidence_type": "analogical_evidence",
        "relation_type": "mirrored_component",
        "transferability": {
            "can_transfer_issue_type": True,
            "can_transfer_repair_plan": True,
            "can_transfer_staffing": True,
            "can_transfer_severity": True,
            "can_transfer_material_names": "category_only",
            "can_transfer_material_codes": False,
            "reason": "左右下摆臂维修模式可类比，但左侧物料编码不能直接迁移到右侧。",
        },
    }

    result = run_issue_stage(
        request=right_request,
        car_info=CAR_INFO,
        evidence=HistoryEvidenceBuckets(
            supporting_cases=[analogical_case],
            weak_cases=[],
            conflicting_cases=[],
            fault_atoms=[
                {
                    "atom_id": "A1",
                    "component": "摆臂",
                    "orientation": "右下",
                    "symptom": "磨损",
                    "raw_text": "右下摆臂球头磨损",
                }
            ],
            case_portfolio=[
                {
                    "case_id": "LEFT-ANALOGY",
                    "evidence_type": "analogical_evidence",
                    "relation_type": "mirrored_component",
                    "transferability": analogical_case["transferability"],
                }
            ],
        ),
        config=_config(issue_mode="textual_rule"),
        manifest=ArtifactManifest(),
    )

    assert result.analysis["evidence_assessment"]["status"] == "analogical_supported"
    assert result.analysis["claim_evidence"]
    assert result.analysis["decision_readiness"]["needs_review"] is True
    assert result.analysis["spare_in_history"] == {}
    assert any("material_code_not_transferable" in note for note in result.analysis["decision_readiness"]["blocking_uncertainties"])


def test_issue_llm_normalization_accepts_structured_confidence() -> None:
    """Structured confidence payloads should not crash normalization."""

    normalized = _normalize_llm_analysis(
        {
            "confirmed_issue": "左下摆臂球头磨损",
            "repair_plan": "更换摆臂",
            "confidence": {"level": "high", "score": 0.9},
        },
        seed={"issue_type": "机械", "confirmed_issue": "旧结论", "repair_plan": "旧方案"},
    )

    assert normalized["confidence"] == {"level": "high", "score": 0.9}


def test_issue_prompt_profile_changes_business_prompt() -> None:
    """prompt_profile should control the actual LLM system prompt text."""

    concise = _issue_system_prompt("concise")
    diagnostic = _issue_system_prompt("diagnostic")

    assert "简洁" in concise
    assert "证据说明" in diagnostic
    assert concise != diagnostic


def test_issue_llm_reasoning_suggestions_do_not_override_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Malformed LLM reasoning rows should stay trace-only, not business contract.

    Real LLMs can return richer but unstable reasoning objects.  The service may
    keep them for audit, but the public reasoning contract must still be
    generated by deterministic post-processing so dispatcher UI code receives
    stable fields.
    """

    history = run_history_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        history_cases=HISTORY_CASES,
        config=_config(history_mode="textual_rule"),
        manifest=ArtifactManifest(),
    )

    def _malformed_reasoning(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "confirmed_issue": "LLM 短结论",
            "issue_type": "机械",
            "repair_plan": "LLM 维修方案",
            "confidence": 0.8,
            "needs_review": False,
            "claim_evidence": [{"unexpected": "shape"}],
            "decision_readiness": {"status": "ambiguous"},
        }

    monkeypatch.setattr("delta_customer_request.core.open_stages.issue._llm_issue_payload", _malformed_reasoning)
    result = run_issue_stage(
        request=REQUEST,
        car_info=CAR_INFO,
        evidence=history.evidence,
        config=_config(issue_mode="textual_llm"),
        manifest=ArtifactManifest(),
    )

    assert result.analysis["confirmed_issue"] == "LLM 短结论"
    assert result.analysis["llm_reasoning_suggestions"]["claim_evidence"] == [{"unexpected": "shape"}]
    assert all({"field", "claim", "evidence_type", "case_ids", "reasoning"} <= set(row) for row in result.analysis["claim_evidence"])
    assert {"ready_for_auto_process", "needs_review", "blocking_uncertainties"} <= set(result.analysis["decision_readiness"])


def test_material_relevance_llm_filters_unrelated_spares_from_selected_history(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM relevance should choose material rows, not whole historical orders."""

    request = RequestPayload(
        request_id="REQ-TIRE",
        request_date="2026-06-10",
        car_id="青KDR006",
        description="右后轮胎报废-更换右后轮胎（缺件）",
        service_suspension=False,
    )
    multi_material_case = {
        "request_id": "KHFK2025101404122",
        "description": "右后轮胎和卷舌锁维修",
        "repair_plan": "更换轮胎和卷舌锁",
        "issue_type": "机械",
        "spares": {
            "卷舌锁 规格:SB07-B": {"code": "LOCK", "quantity": 1},
            "轮胎 规格:7.5R16 14花纹 CB999": {"code": "TIRE-750", "quantity": 1},
        },
        "evidence_type": "direct_evidence",
        "relation_type": "same_component_same_orientation",
        "transferability": {"can_transfer_material_names": "exact", "can_transfer_material_codes": False},
    }

    def _select_only_tire(*_args: object, candidates: list[object], **_kwargs: object) -> dict[str, object]:
        selected_ids = [item.id for item in candidates if "轮胎" in item.text]
        return {"selected_ids": selected_ids, "confidence": 0.91, "needs_review": False, "reason": "只与轮胎故障相关"}

    monkeypatch.setattr("delta_customer_request.core.open_stages.material_relevance._run_relevance_llm", _select_only_tire)

    result = run_material_relevance_stage(
        request=request,
        analysis={"spare_in_history": {}},
        evidence=HistoryEvidenceBuckets(
            supporting_cases=[multi_material_case],
            weak_cases=[],
            conflicting_cases=[],
            fault_atoms=[
                {
                    "atom_id": "A1",
                    "component": "轮胎",
                    "orientation": "右后",
                    "symptom": "报废",
                    "raw_text": "右后轮胎报废-更换右后轮胎（缺件）",
                }
            ],
            case_portfolio=[],
        ),
        config=_config(material_mode="textual_llm"),
        manifest=ArtifactManifest(),
    )

    assert list(result.spare_in_history) == ["轮胎 规格:7.5R16 14花纹 CB999"]
    excluded = [row for row in result.relevance_rows if row["decision"] == "exclude_unrelated"]
    assert excluded and excluded[0]["history_name"] == "卷舌锁 规格:SB07-B"
    assert result.trace["material_relevance_refinement_provider"] == "fake"


def test_material_relevance_keeps_one_primary_row_for_same_material_need(monkeypatch: pytest.MonkeyPatch) -> None:
    """Related alternatives for the same current fault should not all become required spares."""

    request = RequestPayload(
        request_id="REQ-TIRE",
        request_date="2026-06-10",
        car_id="青KDR006",
        description="右后轮胎报废-更换右后轮胎（缺件）",
        service_suspension=False,
    )
    primary_case = {
        "request_id": "PRIMARY",
        "description": "右后轮胎报废-更换右后轮胎",
        "repair_plan": "更换右后轮胎",
        "issue_type": "机械",
        "spares": {"轮胎 规格225/75 R17.5 14PR 花纹:CR960A": {"code": "TIRE-225", "quantity": 1}},
        "evidence_type": "direct_evidence",
        "relation_type": "same_component_same_orientation",
        "transferability": {"can_transfer_material_names": "exact", "can_transfer_material_codes": False},
    }
    alternative_case = {
        "request_id": "ALT",
        "description": "右后轮胎和卷舌锁维修",
        "repair_plan": "更换轮胎和卷舌锁",
        "issue_type": "机械",
        "spares": {
            "轮胎 规格:7.5R16 14花纹 CB999": {"code": "TIRE-750", "quantity": 1},
            "卷舌锁 规格:SB07-B": {"code": "LOCK", "quantity": 1},
        },
        "evidence_type": "direct_evidence",
        "relation_type": "same_component_same_orientation",
        "transferability": {"can_transfer_material_names": "exact", "can_transfer_material_codes": False},
    }

    def _select_all_tires(*_args: object, candidates: list[object], **_kwargs: object) -> dict[str, object]:
        return {
            "selected_ids": [item.id for item in candidates if "轮胎" in item.text],
            "confidence": 0.96,
            "needs_review": False,
            "reason": "轮胎物料都与当前故障相关",
        }

    monkeypatch.setattr("delta_customer_request.core.open_stages.material_relevance._run_relevance_llm", _select_all_tires)

    result = run_material_relevance_stage(
        request=request,
        analysis={"spare_in_history": {}},
        evidence=HistoryEvidenceBuckets(
            supporting_cases=[primary_case, alternative_case],
            weak_cases=[],
            conflicting_cases=[],
            fault_atoms=[
                {
                    "atom_id": "A1",
                    "component": "轮胎",
                    "orientation": "右后",
                    "symptom": "报废",
                    "raw_text": "右后轮胎报废-更换右后轮胎（缺件）",
                }
            ],
            case_portfolio=[],
        ),
        config=_config(material_mode="textual_llm"),
        manifest=ArtifactManifest(),
    )

    assert list(result.spare_in_history) == ["轮胎 规格225/75 R17.5 14PR 花纹:CR960A"]
    alternative = next(row for row in result.relevance_rows if row["history_name"] == "轮胎 规格:7.5R16 14花纹 CB999")
    assert alternative["decision"] == "exclude_alternative"


def test_material_relevance_llm_error_falls_back_to_textual_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    """A relevance LLM failure should not fail the workflow."""

    def _raise(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise RuntimeError("simulated relevance failure")

    monkeypatch.setattr("delta_customer_request.core.open_stages.material_relevance._run_relevance_llm", _raise)

    result = run_material_relevance_stage(
        request=REQUEST,
        analysis={"spare_in_history": {}},
        evidence=HistoryEvidenceBuckets(
            supporting_cases=[HISTORY_CASES[0], HISTORY_CASES[1]],
            weak_cases=[],
            conflicting_cases=[],
            fault_atoms=[
                {
                    "atom_id": "A1",
                    "component": "摆臂",
                    "orientation": "左下",
                    "symptom": "磨损",
                    "raw_text": "左下摆臂球头磨损",
                }
            ],
            case_portfolio=[],
        ),
        config=_config(material_mode="textual_llm"),
        manifest=ArtifactManifest(),
    )

    assert result.trace["material_relevance_llm_error"]["type"] == "RuntimeError"
    assert result.spare_in_history["前悬右下摆臂组件"]["review_required"] is True
    assert result.spare_in_history["前悬右下摆臂组件"]["transfer_scope"] == "category_only"


def test_materialless_review_guard_blocks_completed_when_issue_needs_review() -> None:
    """A review-needed analysis with no orderable materials should not complete."""

    assert _needs_materialless_human_fallback(
        analysis={
            "decision_readiness": {"needs_review": True, "blocking_uncertainties": ["analogical evidence only"]},
            "history_evidence": {
                "supporting_cases": [
                    {
                        "request_id": "ANALOGY",
                        "spares": {"前悬左下摆臂组件": {"code": "LEFT", "quantity": 1}},
                    }
                ]
            },
            "spare_in_history": {},
        },
        spare_required={},
        spare_unknown={},
    )

    assert not _needs_materialless_human_fallback(
        analysis={"decision_readiness": {"needs_review": False}, "history_evidence": {"supporting_cases": []}},
        spare_required={},
        spare_unknown={},
    )


@pytest.mark.parametrize("mode", ["textual_rule", "local_model", "textual_llm", "local_model_llm", "llm_only"])
def test_material_stage_supports_all_modes_and_flags_ambiguity(mode: OpenStageMode) -> None:
    result = run_material_stage(
        spare_in_history={"减震器组件": {"code": "HISTORY-CODE", "quantity": 1}},
        parts_rows=[
            {"name": "减震器组件一", "code": "P-1", "sheet": "测试物料表", "quantity": 1},
            {"name": "减震器组件二", "code": "P-2", "sheet": "测试物料表", "quantity": 1},
        ],
        material_codes={},
        config=_config(material_mode=mode),
        manifest=ArtifactManifest(),
        current_car_type="WLR-5",
        similar_cases=HISTORY_CASES,
    )

    assert result.trace["material_matching_mode"] == mode
    assert result.material_review_flags
    assert result.material_review_flags[0]["flag"] == "存在相似物料"
    if mode in {"textual_llm", "local_model_llm", "llm_only"}:
        assert result.review_rows[0]["llm_candidate_selection"]["provider"] == "fake"


def test_material_llm_exception_falls_back_to_review_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM candidate-review failures should keep the human review row."""

    def _raise_llm_error(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise RuntimeError("simulated llm material failure")

    monkeypatch.setattr("delta_customer_request.core.open_stages.material._run_candidate_llm", _raise_llm_error)
    manifest = ArtifactManifest()

    result = run_material_stage(
        spare_in_history={"减震器组件": {"code": "HISTORY-CODE", "quantity": 1}},
        parts_rows=[
            {"name": "减震器组件一", "code": "P-1", "sheet": "测试物料表", "quantity": 1},
            {"name": "减震器组件二", "code": "P-2", "sheet": "测试物料表", "quantity": 1},
        ],
        material_codes={},
        config=_config(material_mode="textual_llm"),
        manifest=manifest,
        current_car_type="WLR-5",
        similar_cases=HISTORY_CASES,
    )

    row = result.review_rows[0]
    assert row["review_flag"]["flag"] == "存在相似物料"
    assert "llm_candidate_selection" not in row
    assert row["llm_error"]["type"] == "RuntimeError"
    assert result.trace["material_llm_error_count"] == 1
    assert any("Material LLM review failed" in warning for warning in manifest.warnings)


def test_material_llm_review_can_downgrade_matched_row_to_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    """LLM review can block a risky deterministic material match.

    The LLM does not create orderable spares, but it is allowed to say a
    deterministic matched row is not safe enough.  In that case the row must
    become dispatcher review instead of staying in ``spare_required``.
    """

    def _needs_review(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "selected_candidate_id": "1",
            "confidence": 0.42,
            "needs_review": True,
            "reason": "历史物料是 U型螺母，但候选是 U型螺栓，必须人工确认。",
            "provider": "fake",
            "model": "fake-json",
        }

    monkeypatch.setattr("delta_customer_request.core.open_stages.material._run_candidate_llm", _needs_review)
    result = run_material_stage(
        spare_in_history={"后钢板弹簧U型螺母 2900023A": {"code": "QT-KS-00012", "quantity": 2}},
        parts_rows=[
            {"name": "后钢板弹簧", "code": "XS-Z-2912-00018-00-5", "sheet": "19人车随车备件清单", "quantity": 11},
            {"name": "后钢板弹簧U型螺栓", "code": "XS-Z-2912-00019-01-5", "sheet": "19人车随车备件清单", "quantity": 5},
        ],
        material_codes={
            "XS-Z-2912-00018-00-5": {"new_code": "XS-Z-2912-00018-00-5", "description": "后钢板弹簧"},
            "XS-Z-2912-00019-01-5": {"new_code": "XS-Z-2912-00019-01-5", "description": "后钢板弹簧U型螺栓"},
        },
        config=_config(material_mode="textual_llm"),
        manifest=ArtifactManifest(),
        current_car_type="WLR-19",
        similar_cases=HISTORY_CASES,
        request_description="右后钢板断，右后钢板U型螺栓锈死需要更换",
    )

    row = result.review_rows[0]
    assert row["status"] == "matched_llm_review_required"
    assert row["final_status"] == "matched_review_required"
    assert "后钢板弹簧U型螺母 2900023A" in result.spare_unknown
    assert result.spare_required == {}
    assert "U型螺母" in row["reason"]


def test_material_local_provider_trace_error_does_not_fail_match(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local-model trace provider loading is diagnostic and must be non-fatal."""

    def _raise_provider_error(*_args: object, **_kwargs: object) -> str:
        raise RuntimeError("simulated embedding provider failure")

    monkeypatch.setattr("delta_customer_request.core.open_stages.material._touch_embedding_provider", _raise_provider_error)
    manifest = ArtifactManifest()

    result = run_material_stage(
        spare_in_history={"减震器组件": {"code": "HISTORY-CODE", "quantity": 1}},
        parts_rows=[
            {"name": "减震器组件一", "code": "P-1", "sheet": "测试物料表", "quantity": 1},
            {"name": "减震器组件二", "code": "P-2", "sheet": "测试物料表", "quantity": 1},
        ],
        material_codes={},
        config=_config(material_mode="local_model"),
        manifest=manifest,
        current_car_type="WLR-5",
        similar_cases=HISTORY_CASES,
    )

    assert result.material_review_flags
    assert result.trace["material_candidate_provider"] == "textual_rule_fallback"
    assert result.trace["material_embedding_error"]["type"] == "RuntimeError"
    assert any("Material embedding provider trace failed" in warning for warning in manifest.warnings)


def test_material_matching_prioritizes_history_code_and_filters_review_noise() -> None:
    """Historical code/spec agreement should beat loose name similarity."""

    result = run_material_stage(
        spare_in_history={"减震器组件": {"code": "XS-Z-2901-00048-00-5", "quantity": 1}},
        parts_rows=[
            {"name": "减震器组件一", "code": "XS-Z-2905-00055-00-5", "sheet": "测试物料表", "quantity": 5},
            {"name": "减震器组件 规格:2901-00048", "code": "XS-Z-2901-00048-00-5", "sheet": "测试物料表", "quantity": 2},
            {"name": "主减速器", "code": "XS-Z-2400-00017-00-5", "sheet": "测试物料表", "quantity": 1},
        ],
        material_codes={},
        config=_config(material_mode="textual_rule"),
        manifest=ArtifactManifest(),
        current_car_type="WLR-5",
        similar_cases=HISTORY_CASES,
    )

    row = result.review_rows[0]
    assert row["selected_candidate"]["parts_code"] == "XS-Z-2901-00048-00-5"
    assert result.spare_unknown["减震器组件"]["code"] == "XS-Z-2901-00048-00-5"
    review_names = [item["parts_name"] for item in row["review_flag"]["top_candidates"]]
    assert "减震器组件 规格:2901-00048" in review_names
    assert "主减速器" not in review_names


def test_material_review_rows_distinguish_functional_similarity_from_orderability() -> None:
    """Material diagnostics should show semantic relation separately from orderability."""

    result = run_material_stage(
        spare_in_history={"前悬左下摆臂组件": {"code": "LEFT-CODE", "quantity": 1, "transfer_scope": "category_only", "review_required": True}},
        parts_rows=[
            {"name": "前悬右下摆臂组件", "code": "RIGHT-CODE", "sheet": "测试物料表", "quantity": 1},
            {"name": "前悬左下摆臂组件", "code": "LEFT-CODE", "sheet": "测试物料表", "quantity": 1},
        ],
        material_codes={"RIGHT-CODE": {"new_code": "RIGHT-NEW", "description": "右下摆臂"}, "LEFT-CODE": {"new_code": "LEFT-NEW", "description": "左下摆臂"}},
        config=_config(material_mode="textual_rule"),
        manifest=ArtifactManifest(),
        current_car_type="WLR-5",
        similar_cases=HISTORY_CASES,
        request_description="右下摆臂球头磨损",
    )

    row = result.review_rows[0]
    assert row["normalized_history_material"]["functional_part"] == "摆臂"
    assert row["semantic_relation_to_request"]["relation"] in {"mirrored_equivalent", "same_family"}
    assert row["semantic_relation_to_request"]["can_transfer_code"] is False
    assert row["candidate_cluster"]
    assert row["final_status"] in {"matched_review_required", "analogical_hint_only"}


def test_material_llm_candidate_documents_use_review_filtered_context() -> None:
    """LLM material review should not receive unrelated full-list candidates."""

    documents = _candidate_documents(
        {
            "history_name": "减震器组件",
            "history_code": "XS-Z-2901-00048-00-5",
            "candidates": [
                {"parts_name": "减震器组件 规格:2901-00048", "parts_code": "XS-Z-2901-00048-00-5"},
                {"parts_name": "减震器组件一", "parts_code": "XS-Z-2905-00055-00-5"},
                {"parts_name": "主减速器", "parts_code": "XS-Z-2400-00017-00-5"},
                {"parts_name": "后减震器 图号:2915-00002", "parts_code": "XS-Z-2915-00002-00-5"},
            ],
        }
    )

    assert [document.id for document in documents] == ["0", "1", "3"]
    assert all("主减速器" not in document.text for document in documents)


def test_material_llm_candidate_selection_normalizes_schema_variants() -> None:
    """Provider-specific candidate-selection keys should become one review shape."""

    row = {
        "candidates": [
            {"parts_name": "减震器组件一", "parts_code": "P-0"},
            {"parts_name": "减震器组件 规格:2901-00048", "parts_code": "P-1"},
        ]
    }
    review = _normalize_candidate_selection(
        {"selected_candidates": ["1"], "needs_review": True, "reason": "规格更直接"},
        row,
    )

    assert review["selected_candidate_id"] == "1"
    assert review["recommended_candidate"]["parts_code"] == "P-1"
    assert review["needs_review"] is True
    assert review["reason"] == "规格更直接"

    selected_ids_review = _normalize_candidate_selection(
        {"selected_ids": ["0"], "needs_review": False, "rationale": "名称一致"},
        row,
    )
    assert selected_ids_review["selected_candidate_id"] == "0"
    assert selected_ids_review["recommended_candidate"]["parts_code"] == "P-0"
    assert selected_ids_review["reason"] == "名称一致"

    evidence_review = _normalize_candidate_selection(
        {"selected_candidate_id": "1", "needs_review": True, "reason": "规格接近", "evidence": ["规格 2901-00048 一致"]},
        row,
    )
    assert evidence_review["evidence"] == ["规格 2901-00048 一致"]
