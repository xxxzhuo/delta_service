"""Public no-file service entry point for Delta customer-request processing.

This module is the main result of the external-backend refactor.  It keeps the
tested business stages from `delta_customer_request.core`, but changes the boundaries: callers
pass a frontend request payload and a reference-data snapshot/provider, and the
function returns a structured `WorkflowResult` that can be sent back to the
frontend without reading or writing local request/order files.
"""

from __future__ import annotations

from copy import deepcopy
import logging
from time import perf_counter
from typing import Any

from delta_customer_request.core.errors import DeltaV2Error
from delta_customer_request.core.material.car_spares_cache import select_parts_sheet
from delta_customer_request.core.inventory.warehouse_rules import enrich_inventory_and_pricing
from delta_customer_request.core.observability import ArtifactManifest
from delta_customer_request.core.order.collected_info import build_collected_info
from delta_customer_request.core.order.order_builder import build_order
from delta_customer_request.core.open_stages import (
    run_history_stage,
    run_issue_stage,
    run_material_relevance_stage,
    run_material_stage,
)
from delta_customer_request.core.proposals.builder import FASTEST_PROPOSAL_KEY, VALUE_PROPOSAL_KEY, build_proposals
from delta_customer_request.core.schemas import request_to_dict
from delta_customer_request.core.staffing.senior_candidates import build_senior_candidates

from .artifacts.sink import ArtifactSink, NoopArtifactSink
from .config import ServiceConfig
from .errors import CustomerRequestServiceError, WorkflowErrorPayload, error_payload
from .models import CustomerRequest, WorkflowResult, WorkflowTrace, parse_customer_request
from .reference_data.models import ReferenceDataSnapshot
from .reference_data.provider import ReferenceDataProvider


CANONICAL_FASTEST_RESPONSE_KEY = "fastest_response"
logger = logging.getLogger(__name__)


def _record_artifact(
    *,
    sink: ArtifactSink,
    trace: WorkflowTrace,
    name: str,
    payload: Any,
) -> None:
    """Record an artifact through the optional sink and attach its reference."""

    artifact_ref = sink.record(name, payload)
    if artifact_ref:
        trace.artifacts[name] = artifact_ref


def _record_stage_timing(
    *,
    timings: dict[str, float],
    trace_id: str | None,
    stage: str,
    started_at: float,
) -> None:
    """Record and log one processing-stage duration."""

    elapsed_ms = round((perf_counter() - started_at) * 1000, 2)
    timings[stage] = elapsed_ms
    logger.info(
        "delta_customer_request stage completed",
        extra={"trace_id": trace_id or "", "stage": stage, "elapsed_ms": elapsed_ms},
    )


def _similar_case_summary(ranked_cases: list[dict[str, Any]], *, limit: int = 3) -> list[dict[str, Any]]:
    """Return dispatcher-safe summaries for the top historical matches.

    The full history rows stay available through optional artifacts/raw payloads,
    but the Ops review page only needs enough evidence to audit the automatic
    analysis: request number, problem category, and historical material usage.
    """

    rows: list[dict[str, Any]] = []
    for item in ranked_cases[:limit]:
        spares = []
        for name, payload in (item.get("spares") or {}).items():
            if isinstance(payload, dict):
                spares.append(
                    {
                        "name": name,
                        "code": payload.get("code") or "",
                        "quantity": int(payload.get("quantity") or 0),
                    }
                )
            else:
                spares.append({"name": name, "code": "", "quantity": 0})
        rows.append(
            {
                "request_id": item.get("request_id") or "",
                "issue_type": item.get("issue_type") or "未分类",
                "similarity": item.get("similarity"),
                "spares": spares,
            }
        )
    return rows


def _history_evidence_summary(evidence: Any, *, limit_each: int = 3) -> dict[str, list[dict[str, Any]]]:
    """Return dispatcher-facing history evidence grouped by support quality."""

    return {
        "supporting_cases": _similar_case_summary(evidence.supporting_cases, limit=limit_each),
        "weak_cases": _similar_case_summary(evidence.weak_cases, limit=limit_each),
        "conflicting_cases": _similar_case_summary(evidence.conflicting_cases, limit=limit_each),
    }


def _snapshot_from(reference_data: ReferenceDataSnapshot | ReferenceDataProvider) -> ReferenceDataSnapshot:
    """Resolve a snapshot from either a direct snapshot or provider object."""

    if isinstance(reference_data, ReferenceDataSnapshot):
        return reference_data
    return reference_data.current_snapshot()


def _resolve_agent(config: ServiceConfig, agent: Any | None) -> Any:
    """Return the configured issue-analysis agent.

    The service keeps deterministic behavior as the default because this is the
    only fully wired agent today.  Non-deterministic modes must pass an explicit
    agent so production wiring cannot accidentally pretend the placeholder LLM
    adapter is ready.
    """

    if agent is not None:
        return agent
    if config.agent_mode == "deterministic":
        return DeterministicIssueAnalysisAgent()
    raise CustomerRequestServiceError(
        error_payload(
            code="AGENT_NOT_CONFIGURED",
            stage="issue_analysis",
            message=f"Agent mode `{config.agent_mode}` requires an explicit agent instance.",
            user_message="故障分析服务暂未配置完成，请稍后重试或转人工处理。",
            retryable=False,
            requires_human_review=True,
        )
    )


def _open_stage_trace_summary(trace_payload: dict[str, Any]) -> list[str]:
    """Render open-stage trace into compact manifest decisions."""

    if not trace_payload:
        return []
    # Trace values now include nested audit dictionaries such as
    # `history_llm_application`; avoid set membership checks that require
    # hashable values while still suppressing empty scalars.
    parts = [f"{key}={value}" for key, value in trace_payload.items() if value is not None and value != ""]
    return [f"Open-stage analysis trace: {', '.join(parts)}."] if parts else []


def _select_proposal_name(analysis: dict[str, Any], config: ServiceConfig) -> str:
    """Apply service-configurable proposal selection while preserving v2 keys."""

    emergency = int(analysis.get("emregency_grade") or analysis.get("emergency_grade") or 0)
    importance = int(analysis.get("importance_grade") or 0)
    policy = config.proposal_policy
    request_info = analysis.get("request_info") if isinstance(analysis.get("request_info"), dict) else {}
    service_suspension = bool(request_info.get("service_suspension") or analysis.get("service_suspension"))
    safety_issue = bool(analysis.get("safety_issue"))
    if not safety_issue:
        safety_text = " ".join(
            str(analysis.get(key) or "")
            for key in ("risk_summary", "confirmed_issue", "repair_plan")
        )
        safety_issue = any(term in safety_text for term in ("安全", "高压", "制动", "转向", "电池", "停运"))
    if service_suspension or safety_issue or emergency >= policy.urgent_emergency_threshold or emergency + importance > policy.urgent_sum_threshold:
        return FASTEST_PROPOSAL_KEY
    proposals = analysis.get("proposals") if isinstance(analysis.get("proposals"), dict) else {}
    mine_owner = proposals.get(VALUE_PROPOSAL_KEY) if isinstance(proposals.get(VALUE_PROPOSAL_KEY), dict) else {}
    relationship_flags = any(
        bool(analysis.get(key))
        for key in ("repeated_issue", "key_customer", "customer_sensitive")
    )
    if relationship_flags and mine_owner and mine_owner.get("dispatch_status") != "needs_review":
        return VALUE_PROPOSAL_KEY
    return "cost_optimized"


def _add_public_aliases(payload: dict[str, Any], *, config: ServiceConfig) -> dict[str, Any]:
    """Add corrected public field names while optionally keeping legacy aliases."""

    rendered = deepcopy(payload)
    if "emregency_grade" in rendered:
        rendered["emergency_grade"] = rendered["emregency_grade"]
        if not config.emit_legacy_aliases:
            rendered.pop("emregency_grade", None)
    if "spare_unknow" in rendered:
        rendered["spare_unknown"] = rendered["spare_unknow"]
        if not config.emit_legacy_aliases:
            rendered.pop("spare_unknow", None)
    proposals = rendered.get("proposals")
    if isinstance(proposals, dict) and FASTEST_PROPOSAL_KEY in proposals:
        proposals[CANONICAL_FASTEST_RESPONSE_KEY] = proposals[FASTEST_PROPOSAL_KEY]
        if not config.emit_legacy_aliases:
            proposals.pop(FASTEST_PROPOSAL_KEY, None)
    if rendered.get("selected_proposal_name") == FASTEST_PROPOSAL_KEY:
        rendered["selected_proposal_name"] = CANONICAL_FASTEST_RESPONSE_KEY
        if config.emit_legacy_aliases:
            rendered["selected_proposal_name_legacy"] = FASTEST_PROPOSAL_KEY
    return rendered


def _failed_result(
    *,
    error: WorkflowErrorPayload,
    request: CustomerRequest | None,
    trace: WorkflowTrace,
) -> WorkflowResult:
    """Build a failed service result with a stable error envelope."""

    return WorkflowResult(
        status="failed",
        request_id=request.request_id if request else None,
        trace=trace,
        errors=[error],
    )


def _extend_trace_from_manifest(trace: WorkflowTrace, manifest: ArtifactManifest | None) -> None:
    """Copy manifest warnings/decisions into the public trace without duplicates."""

    if not manifest:
        return
    for warning in manifest.warnings:
        if warning not in trace.warnings:
            trace.warnings.append(warning)
    for decision in manifest.decisions:
        if decision not in trace.decisions:
            trace.decisions.append(decision)


def _review_reason(code: str, message: str, *, stage: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build one dispatcher-facing reason explaining why manual review is needed."""

    return {
        "code": code,
        "stage": stage,
        "message": message,
        "details": details or {},
    }


def _human_fallback_reasons(
    *,
    spare_unknown: dict[str, Any],
    review_rows: list[dict[str, Any]],
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Summarize material fallback causes for the dispatcher review screen."""

    reasons: list[dict[str, Any]] = []
    for key, payload in spare_unknown.items():
        detail_payload = payload if isinstance(payload, dict) else {"value": payload}
        reasons.append(
            _review_reason(
                "SPARE_UNKNOWN",
                f"物料 `{detail_payload.get('name') or key}` 未能自动确认，需要调度员人工选择或修正数量。",
                stage="material_matching",
                details={"material_key": key, **detail_payload},
            )
        )
    for row in review_rows:
        if not isinstance(row, dict):
            continue
        status = row.get("status")
        if status == "matched_code_map_missing":
            reasons.append(
                _review_reason(
                    "MATERIAL_CODE_MAP_MISSING",
                    f"历史物料 `{row.get('history_name') or '未记录'}` 已在车型物料表找到候选，但一料多码缺少对应编码。",
                    stage="material_code_map",
                    details={
                        "history_name": row.get("history_name"),
                        "history_code": row.get("history_code"),
                        "selected_candidate": row.get("selected_candidate"),
                    },
                )
            )
        elif status in {"ambiguous_candidates", "no_reliable_match"}:
            reasons.append(
                _review_reason(
                    "MATERIAL_MATCH_AMBIGUOUS",
                    f"历史物料 `{row.get('history_name') or '未记录'}` 存在多个相似候选或未达到可靠匹配阈值。",
                    stage="material_matching",
                    details={"history_name": row.get("history_name"), "candidates": row.get("candidates") or []},
                )
            )
    for warning in warnings:
        reasons.append(_review_reason("DATA_QUALITY_WARNING", warning, stage="data_quality"))
    return reasons


def _history_evidence_has_spares(analysis: dict[str, Any]) -> bool:
    """Return whether history evidence contains materials that were not emitted.

    This guard catches a dangerous state exposed by LLM small-sample replay:
    evidence can be marked review-needed or non-exact, leaving
    ``spare_in_history`` empty. If the source history rows did contain spares,
    silently completing a no-material order would hide the reason from the
    dispatcher, so the service must route it to manual review instead.
    """

    evidence = analysis.get("history_evidence") or {}
    for group_name in ("supporting_cases", "weak_cases", "conflicting_cases"):
        for item in evidence.get(group_name) or []:
            if isinstance(item, dict) and item.get("spares"):
                return True
    return False


def _all_parts_catalog_rows(parts_catalog: dict[str, list[dict[str, Any]]], primary_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return current-model rows first, followed by all outbound material rows."""

    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    def add(row: dict[str, Any]) -> None:
        key = (str(row.get("sheet") or ""), str(row.get("code") or ""), str(row.get("name") or ""))
        if key in seen:
            return
        seen.add(key)
        rows.append(row)

    for row in primary_rows:
        add(row)
    for sheet_rows in parts_catalog.values():
        for row in sheet_rows:
            add(row)
    return rows


def _needs_materialless_human_fallback(
    *,
    analysis: dict[str, Any],
    spare_required: dict[str, Any],
    spare_unknown: dict[str, Any],
) -> bool:
    """Return whether a no-material result should become dispatcher review."""

    if spare_required or spare_unknown:
        return False
    readiness = analysis.get("decision_readiness") if isinstance(analysis.get("decision_readiness"), dict) else {}
    return bool(readiness.get("needs_review") and _history_evidence_has_spares(analysis))


def _materialless_human_fallback_reasons(*, analysis: dict[str, Any], warnings: list[str]) -> list[dict[str, Any]]:
    """Explain why a no-material analysis was routed to human review."""

    reasons = [
        _review_reason(
            "MATERIAL_EVIDENCE_REVIEW_REQUIRED",
            "历史案例包含物料信息，但当前证据用途或 LLM/规则判断不足以自动形成可下单物料清单，请调度员人工确认。",
            stage="material_matching",
            details={
                "decision_readiness": analysis.get("decision_readiness") or {},
                "spare_in_history_keys": sorted((analysis.get("spare_in_history") or {}).keys()),
                "history_supporting_case_ids": [
                    item.get("request_id")
                    for item in ((analysis.get("history_evidence") or {}).get("supporting_cases") or [])
                    if isinstance(item, dict)
                ],
            },
        )
    ]
    reasons.extend(_review_reason("DATA_QUALITY_WARNING", warning, stage="data_quality") for warning in warnings)
    return reasons


def _waiting_spare_reasons(*, pending_reasons: list[str], warnings: list[str]) -> list[dict[str, Any]]:
    """Summarize pending-spare and data-quality causes for review/capture output."""

    reasons = [
        _review_reason("SPARE_STOCK_PENDING", reason, stage="inventory")
        for reason in pending_reasons
    ]
    reasons.extend(_review_reason("DATA_QUALITY_WARNING", warning, stage="data_quality") for warning in warnings)
    return reasons


def process_customer_request(
    *,
    request: CustomerRequest | dict[str, Any],
    reference_data: ReferenceDataSnapshot | ReferenceDataProvider,
    config: ServiceConfig | None = None,
    trace_id: str | None = None,
    artifact_sink: ArtifactSink | None = None,
    agent: Any | None = None,
) -> WorkflowResult:
    """Process one frontend request using an already prepared data snapshot.

    Args:
        request: Frontend request payload, either directly statement-shaped or
            wrapped under a `request` key.
        reference_data: A `ReferenceDataSnapshot` or provider such as
            `ExcelReferenceDataProvider`/`JiandaoyunReferenceDataSync`.
        config: Service-level knobs for matching, proposal, artifacts, and
            agent mode. Defaults keep current v2 behavior.
        trace_id: Optional request trace ID supplied by the external backend.
        artifact_sink: Optional sink for audit artifacts. If omitted, no files
            or intermediate artifacts are persisted.
        agent: Optional injected issue-analysis agent.

    Returns:
        A `WorkflowResult` that can be serialized and returned to the frontend.
    """

    config = config or ServiceConfig()
    sink = artifact_sink or NoopArtifactSink()
    trace = WorkflowTrace(trace_id=trace_id)
    parsed_request: CustomerRequest | None = None
    manifest: ArtifactManifest | None = None
    stage_timings_ms: dict[str, float] = {}
    try:
        parsed_request = parse_customer_request(request)
        snapshot = _snapshot_from(reference_data)
        trace.data_snapshot_id = snapshot.snapshot_id
        sources = snapshot.to_sources_dict()
        manifest = ArtifactManifest()
        delta_config = config.to_delta_workflow_config()
        request_payload = parsed_request.to_delta_request()

        car_info = dict(sources["vehicles"].get(parsed_request.car_id) or {})
        if not car_info:
            raise CustomerRequestServiceError(
                error_payload(
                    code="VEHICLE_NOT_FOUND",
                    stage="vehicle_lookup",
                    message=f"No vehicle row matched car_id `{parsed_request.car_id}`.",
                    user_message="未找到该车牌号对应的一车一档记录，请人工确认车辆信息。",
                    requires_human_review=True,
                    details={"car_id": parsed_request.car_id},
                )
            )
        customer_info = dict(sources["customers"].get(car_info["customer_name"]) or {})
        if not customer_info:
            raise CustomerRequestServiceError(
                error_payload(
                    code="CUSTOMER_NOT_FOUND",
                    stage="customer_lookup",
                    message=f"No customer row matched vehicle customer `{car_info['customer_name']}`.",
                    user_message="未找到车辆所属客户的一矿一档记录，请人工确认客户信息。",
                    requires_human_review=True,
                    details={"customer_name": car_info.get("customer_name")},
                )
            )

        try:
            sheet_name, parts_rows = select_parts_sheet(car_info["car_type"], sources["parts_catalog"], manifest)
        except ValueError as error:
            raise CustomerRequestServiceError(
                error_payload(
                    code="PARTS_SHEET_NOT_FOUND",
                    stage="parts_sheet_lookup",
                    message=str(error),
                    user_message="未找到该车型对应的物料表，请人工确认车型和备件信息。",
                    requires_human_review=True,
                    details={"car_type": car_info.get("car_type"), "car_id": parsed_request.car_id},
                )
            ) from error
        manifest.decide(f"Selected parts sheet `{sheet_name}` for car type `{car_info['car_type']}`.")
        _record_artifact(sink=sink, trace=trace, name="car_specific_spares", payload=parts_rows)
        outbound_parts_rows = _all_parts_catalog_rows(sources["parts_catalog"], parts_rows)

        stage_started_at = perf_counter()
        history_result = run_history_stage(
            request=request_payload,
            car_info=car_info,
            history_cases=sources["history_cases"],
            config=config,
            manifest=manifest,
        )
        _record_stage_timing(
            timings=stage_timings_ms,
            trace_id=trace.trace_id,
            stage="run_history_stage",
            started_at=stage_started_at,
        )
        similar_cases = history_result.similar_cases
        _record_artifact(sink=sink, trace=trace, name="similar_records", payload=similar_cases)
        _record_artifact(sink=sink, trace=trace, name="history_retrieval_filtered", payload=history_result.evidence.to_dict())
        for name, payload in history_result.artifacts.items():
            _record_artifact(sink=sink, trace=trace, name=name, payload=payload)

        if not car_info.get("current_miles") and similar_cases:
            car_info["current_miles"] = similar_cases[0].get("current_miles") or 0
            if not car_info["current_miles"]:
                manifest.warn("No staged mileage value was available; `current_miles` fell back to 0.")

        if agent is not None:
            issue_agent = _resolve_agent(config, agent)
            stage_started_at = perf_counter()
            analysis = issue_agent.analyze(request=request_payload, car_info=car_info, similar_cases=history_result.evidence.supporting_cases)
            _record_stage_timing(
                timings=stage_timings_ms,
                trace_id=trace.trace_id,
                stage="run_issue_stage",
                started_at=stage_started_at,
            )
            open_stage_trace = {
                **history_result.trace,
                "issue_analysis_mode": "injected_agent",
                "issue_seed_provider": type(agent).__name__,
                "issue_refinement_provider": "none",
                "material_matching_mode": config.open_analysis.material_matching.mode,
            }
        else:
            stage_started_at = perf_counter()
            issue_result = run_issue_stage(
                request=request_payload,
                car_info=car_info,
                evidence=history_result.evidence,
                config=config,
                manifest=manifest,
            )
            _record_stage_timing(
                timings=stage_timings_ms,
                trace_id=trace.trace_id,
                stage="run_issue_stage",
                started_at=stage_started_at,
            )
            analysis = issue_result.analysis
            open_stage_trace = {**history_result.trace, **issue_result.trace}
            for name, payload in issue_result.artifacts.items():
                _record_artifact(sink=sink, trace=trace, name=name, payload=payload)
        analysis["history_evidence"] = history_result.evidence.to_dict()
        analysis["fault_atoms"] = history_result.evidence.fault_atoms
        analysis["history_case_portfolio"] = history_result.evidence.case_portfolio
        analysis["senior_required"] = True
        analysis["senior_required_policy"] = "forced_all_requests_pending_rule_update"
        analysis["parts_sheet_name"] = sheet_name
        analysis["request_info"] = request_to_dict(request_payload)
        analysis["similar_cases"] = _similar_case_summary(history_result.evidence.supporting_cases or similar_cases)
        analysis["history_evidence_summary"] = _history_evidence_summary(history_result.evidence)

        stage_started_at = perf_counter()
        material_relevance_result = run_material_relevance_stage(
            request=request_payload,
            analysis=analysis,
            evidence=history_result.evidence,
            config=config,
            manifest=manifest,
        )
        _record_stage_timing(
            timings=stage_timings_ms,
            trace_id=trace.trace_id,
            stage="run_material_relevance_stage",
            started_at=stage_started_at,
        )
        for name, payload in material_relevance_result.artifacts.items():
            _record_artifact(sink=sink, trace=trace, name=name, payload=payload)
        analysis["spare_in_history_raw"] = analysis.get("spare_in_history", {})
        analysis["spare_in_history"] = material_relevance_result.spare_in_history
        analysis["material_relevance_rows"] = material_relevance_result.relevance_rows
        open_stage_trace = {**open_stage_trace, **material_relevance_result.trace}

        stage_started_at = perf_counter()
        material_result = run_material_stage(
            spare_in_history=analysis.get("spare_in_history", {}),
            parts_rows=outbound_parts_rows,
            material_codes=sources["material_codes"],
            config=config,
            manifest=manifest,
            current_car_type=car_info.get("car_type"),
            similar_cases=history_result.evidence.supporting_cases,
            request_description=request_payload.description,
        )
        _record_stage_timing(
            timings=stage_timings_ms,
            trace_id=trace.trace_id,
            stage="run_material_stage",
            started_at=stage_started_at,
        )
        for name, payload in material_result.artifacts.items():
            _record_artifact(sink=sink, trace=trace, name=name, payload=payload)
        open_stage_trace = {**open_stage_trace, **material_result.trace}
        open_stage_trace["stage_timings_ms"] = dict(stage_timings_ms)
        analysis["open_stage_trace"] = open_stage_trace
        for decision in _open_stage_trace_summary(open_stage_trace):
            manifest.decide(decision)

        spare_required = material_result.spare_required
        spare_unknow = material_result.spare_unknown
        analysis["spare_match_review"] = material_result.review_rows
        analysis["material_review_flags"] = material_result.material_review_flags
        if spare_unknow:
            analysis["spare_required"] = spare_required
            analysis["spare_unknow"] = spare_unknow
            analysis["status"] = "human_fallback"
            analysis["quality_warnings"] = list(manifest.warnings)
            analysis["manual_review_reasons"] = _human_fallback_reasons(
                spare_unknown=spare_unknow,
                review_rows=material_result.review_rows,
                warnings=list(manifest.warnings),
            )
            public_analysis = _add_public_aliases(analysis, config=config)
            fallback_payload = _add_public_aliases(
                {**analysis, "spare_unknow": spare_unknow, "status": "human_fallback"},
                config=config,
            )
            _record_artifact(sink=sink, trace=trace, name="analysis", payload=public_analysis)
            _record_artifact(sink=sink, trace=trace, name="human_fallback", payload=fallback_payload)
            _extend_trace_from_manifest(trace, manifest)
            return WorkflowResult(
                status="human_fallback",
                request_id=parsed_request.request_id,
                trace=trace,
                human_fallback=fallback_payload,
                analysis=public_analysis,
            )

        if _needs_materialless_human_fallback(analysis=analysis, spare_required=spare_required, spare_unknown=spare_unknow):
            analysis["spare_required"] = spare_required
            analysis["spare_unknow"] = spare_unknow
            analysis["status"] = "human_fallback"
            analysis["quality_warnings"] = list(manifest.warnings)
            analysis["manual_review_reasons"] = _materialless_human_fallback_reasons(
                analysis=analysis,
                warnings=list(manifest.warnings),
            )
            public_analysis = _add_public_aliases(analysis, config=config)
            fallback_payload = _add_public_aliases({**analysis, "status": "human_fallback"}, config=config)
            _record_artifact(sink=sink, trace=trace, name="analysis", payload=public_analysis)
            _record_artifact(sink=sink, trace=trace, name="human_fallback", payload=fallback_payload)
            _extend_trace_from_manifest(trace, manifest)
            return WorkflowResult(
                status="human_fallback",
                request_id=parsed_request.request_id,
                trace=trace,
                human_fallback=fallback_payload,
                analysis=public_analysis,
            )

        spare_required, dispatch_status, pending_reasons = enrich_inventory_and_pricing(
            spare_required=spare_required,
            pricing=sources["pricing"],
            inventory=sources["inventory"],
            customer_info=customer_info,
            distance_matrix=sources["distance_matrix"],
            manifest=manifest,
        )
        analysis["spare_required"] = spare_required
        analysis["dispatch_status"] = dispatch_status

        if dispatch_status == "pending_spare":
            analysis["pending_spare_reasons"] = pending_reasons
            analysis["estimated_reorder_days"] = config.proposal_policy.default_reorder_days_text
            analysis["status"] = "waiting_spare"
            analysis["quality_warnings"] = list(manifest.warnings)
            analysis["manual_review_reasons"] = _waiting_spare_reasons(
                pending_reasons=pending_reasons,
                warnings=list(manifest.warnings),
            )
            public_analysis = _add_public_aliases(analysis, config=config)
            waiting_payload = _add_public_aliases(
                {
                    **analysis,
                    "status": "waiting_spare",
                    "dispatch_status": "pending_spare",
                    "pending_spare_reasons": pending_reasons,
                    "estimated_reorder_days": config.proposal_policy.default_reorder_days_text,
                },
                config=config,
            )
            _record_artifact(sink=sink, trace=trace, name="analysis", payload=public_analysis)
            _record_artifact(sink=sink, trace=trace, name="waiting_spare", payload=waiting_payload)
            _extend_trace_from_manifest(trace, manifest)
            return WorkflowResult(
                status="waiting_spare",
                request_id=parsed_request.request_id,
                trace=trace,
                waiting_spare=waiting_payload,
                analysis=public_analysis,
            )

        analysis["senior_maintenance_candidates"] = build_senior_candidates(
            issue_type=analysis.get("issue_type") or "机械",
            customer_info=customer_info,
            senior_skills=sources["senior_skills"],
            staff_schedule=sources["staff_schedule"],
            customers=sources["customers"],
            distance_matrix=sources["distance_matrix"],
        )
        if analysis.get("senior_required"):
            if not analysis["senior_maintenance_candidates"]:
                raise CustomerRequestServiceError(
                    error_payload(
                        code="SENIOR_CANDIDATE_NOT_FOUND",
                        stage="senior_candidate_lookup",
                        message="Senior dispatch was required, but no senior technician candidate matched the issue type.",
                        user_message="该请求需要大工处理，但未找到匹配技能的大工候选，请调度员人工确认人员安排。",
                        requires_human_review=True,
                        details={
                            "senior_required": True,
                            "issue_type": analysis.get("issue_type"),
                            "customer_name": car_info.get("customer_name"),
                            "manual_review_reasons": [
                                "检查大工技能表是否覆盖该故障类型。",
                                "检查大工排班和人员档案是否已同步。",
                            ],
                        },
                    )
                )
            if not any(payload.get("available_date") for payload in analysis["senior_maintenance_candidates"].values()):
                raise CustomerRequestServiceError(
                    error_payload(
                        code="SENIOR_CANDIDATE_UNAVAILABLE",
                        stage="senior_candidate_lookup",
                        message="Senior dispatch was required, but no senior technician candidate had an available date.",
                        user_message="该请求需要大工处理，但候选大工均缺少可派工日期，请调度员人工确认排班。",
                        requires_human_review=True,
                        details={
                            "senior_required": True,
                            "issue_type": analysis.get("issue_type"),
                            "candidates": analysis["senior_maintenance_candidates"],
                            "manual_review_reasons": [
                                "检查大工排班表是否填写可派工日期。",
                                "必要时手动指定工程师和派工时间。",
                            ],
                        },
                    )
                )
        proposals = build_proposals(
            request_date=parsed_request.request_date,
            customer_info=customer_info,
            analysis=analysis,
            config=delta_config,
        )
        for proposal_name, proposal_payload in proposals.items():
            if isinstance(proposal_payload, dict) and proposal_payload.get("distance_warning"):
                manifest.warn(f"Proposal `{proposal_name}` distance fallback: {proposal_payload['distance_warning']}")
        selected_legacy_name = _select_proposal_name(analysis, config)
        if selected_legacy_name not in proposals:
            # Proposal generation de-duplicates equivalent senior technicians.
            # When the urgent branch collapses into the same technician as the
            # cost branch, choose the first retained proposal for order.json.
            selected_legacy_name = next(iter(proposals))
        selected_proposal = proposals[selected_legacy_name]
        analysis["proposals"] = proposals
        analysis["selected_proposal_name"] = selected_legacy_name
        analysis["quality_warnings"] = list(manifest.warnings)

        collected_info = build_collected_info(
            request=request_payload,
            car_info=car_info,
            customer_info=customer_info,
            analysis=analysis,
        )
        order = build_order(
            request=request_payload,
            car_info=car_info,
            customer_info=customer_info,
            analysis=analysis,
            selected_proposal=selected_proposal,
        )
        public_analysis = _add_public_aliases(analysis, config=config)
        public_order = _add_public_aliases(order, config=config)
        _record_artifact(sink=sink, trace=trace, name="analysis", payload=public_analysis)
        _record_artifact(sink=sink, trace=trace, name="collected_info", payload=collected_info)
        _record_artifact(sink=sink, trace=trace, name="order", payload=public_order)
        _extend_trace_from_manifest(trace, manifest)
        return WorkflowResult(
            status="completed",
            request_id=parsed_request.request_id,
            trace=trace,
            order=public_order,
            analysis=public_analysis,
        )
    except CustomerRequestServiceError as exc:
        _extend_trace_from_manifest(trace, manifest)
        return _failed_result(error=exc.payload, request=parsed_request, trace=trace)
    except DeltaV2Error as exc:
        _extend_trace_from_manifest(trace, manifest)
        return _failed_result(
            error=error_payload(
                code=f"{exc.stage.upper()}_FAILED",
                stage=exc.stage,
                message=str(exc),
                user_message="售后请求处理失败，请检查参考数据或转人工处理。",
                requires_human_review=True,
            ),
            request=parsed_request,
            trace=trace,
        )
    except Exception as exc:  # pragma: no cover - defensive service boundary
        _extend_trace_from_manifest(trace, manifest)
        return _failed_result(
            error=error_payload(
                code="UNEXPECTED_ERROR",
                stage="unexpected",
                message=str(exc),
                user_message="系统处理售后请求时发生未知错误，请稍后重试。",
                retryable=True,
            ),
            request=parsed_request,
            trace=trace,
        )
