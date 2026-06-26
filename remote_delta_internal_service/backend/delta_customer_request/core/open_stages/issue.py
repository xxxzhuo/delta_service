"""Switchable issue-analysis stage for Delta open analysis.

The stage keeps the deterministic analyzer as a safe seed, then optionally lets
an LLM refine the result.  LLM providers often return useful but differently
shaped JSON, so this module normalizes those payloads before any field is merged
back into the business-facing analysis.  LLM calls are guarded by the service
fallback policy because issue synthesis should degrade to the deterministic
seed instead of failing a dispatcher-reviewable request when the model endpoint
has a transient transport error.

The stage also attaches balanced-reasoning audit fields.  Direct historical
evidence and analogical evidence can support different decisions: a mirrored
left/right suspension case may inform the repair pattern, but it must not copy
direction-sensitive material codes into the generated material list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from delta_customer_request.config import ServiceConfig
from delta_customer_request.core.agents.issue_analysis_stub import DeterministicIssueAnalysisAgent
from delta_customer_request.core.history.evidence_filter import HistoryEvidenceBuckets
from delta_customer_request.core.schemas import ArtifactManifest, RequestPayload
from semantic_kernel_lite.pipelines.evidence_analysis import JsonAnalysisPipeline

from .common import llm_client


@dataclass
class IssueStageResult:
    """Issue-analysis output plus trace artifacts."""

    analysis: dict[str, Any]
    trace: dict[str, Any]
    artifacts: dict[str, Any] = field(default_factory=dict)


def _deterministic_analysis(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    evidence: HistoryEvidenceBuckets,
) -> dict[str, Any]:
    """Run the existing deterministic issue analyzer on supporting evidence."""

    return DeterministicIssueAnalysisAgent().analyze(
        request=request,
        car_info=car_info,
        similar_cases=evidence.supporting_cases,
    )


def _evidence_status(evidence: HistoryEvidenceBuckets) -> str:
    """Return a compact status for the available history portfolio."""

    types = {item.get("evidence_type") for item in evidence.supporting_cases}
    if "direct_evidence" in types:
        return "direct_supported"
    if "analogical_evidence" in types:
        return "analogical_supported"
    if evidence.conflicting_cases and not evidence.supporting_cases:
        return "conflicting"
    if evidence.supporting_cases:
        return "weak"
    return "insufficient"


def _case_ids(rows: list[dict[str, Any]]) -> list[str]:
    """Return non-empty history request ids from rows."""

    return [str(item.get("request_id") or "") for item in rows if str(item.get("request_id") or "")]


def _analogical_blocking_notes(evidence: HistoryEvidenceBuckets) -> list[str]:
    """Return review notes caused by useful but non-exact evidence."""

    notes: list[str] = []
    for item in evidence.supporting_cases:
        if item.get("evidence_type") != "analogical_evidence":
            continue
        transferability = item.get("transferability") or {}
        if transferability.get("can_transfer_material_codes") is False:
            notes.append(f"{item.get('request_id') or '历史案例'}: material_code_not_transferable")
    return notes


def _fault_atom_analyses(request: RequestPayload, evidence: HistoryEvidenceBuckets, analysis: dict[str, Any]) -> list[dict[str, Any]]:
    """Build per-fault-atom audit summaries for issue analysis."""

    atoms = evidence.fault_atoms or [{"atom_id": "A1", "component": "", "orientation": "", "symptom": "", "raw_text": request.description}]
    rows: list[dict[str, Any]] = []
    for atom in atoms:
        supporting = [
            item
            for item in evidence.supporting_cases
            if not item.get("matched_atom_ids") or atom.get("atom_id") in (item.get("matched_atom_ids") or [])
        ]
        reasoning_mode = "direct" if any(item.get("evidence_type") == "direct_evidence" for item in supporting) else (
            "analogical" if any(item.get("evidence_type") == "analogical_evidence" for item in supporting) else "fallback_default"
        )
        rows.append(
            {
                "atom_id": atom.get("atom_id"),
                "raw_text": atom.get("raw_text"),
                "component": atom.get("component"),
                "orientation": atom.get("orientation"),
                "symptom": atom.get("symptom"),
                "confirmed_issue": analysis.get("confirmed_issue") or "",
                "repair_plan": analysis.get("repair_plan") or "",
                "reasoning_mode": reasoning_mode,
                "evidence_case_ids": _case_ids(supporting),
                "transfer_limits": sorted({flag for item in supporting for flag in (item.get("evidence_risk_flags") or [])}),
                "confidence": 0.9 if reasoning_mode == "direct" else (0.68 if reasoning_mode == "analogical" else 0.4),
            }
        )
    return rows


def _claim_evidence_rows(analysis: dict[str, Any], evidence: HistoryEvidenceBuckets) -> list[dict[str, Any]]:
    """Return field-level claims with evidence type and source cases."""

    status = _evidence_status(evidence)
    direct_ids = _case_ids([item for item in evidence.supporting_cases if item.get("evidence_type") == "direct_evidence"])
    analogical_ids = _case_ids([item for item in evidence.supporting_cases if item.get("evidence_type") == "analogical_evidence"])
    if direct_ids:
        evidence_type = "direct_evidence"
        case_ids = direct_ids
        reasoning = "直接历史证据支持该字段。"
    elif analogical_ids:
        evidence_type = "analogical_evidence"
        case_ids = analogical_ids
        reasoning = "类比历史证据支持维修模式；方向敏感物料编码仍需当前车型表确认。"
    else:
        evidence_type = "fallback_default"
        case_ids = _case_ids(evidence.supporting_cases)
        reasoning = "缺少强历史证据，使用保守默认分析。"
    return [
        {
            "field": "confirmed_issue",
            "claim": analysis.get("confirmed_issue") or "",
            "evidence_type": evidence_type,
            "case_ids": case_ids,
            "reasoning": reasoning,
        },
        {
            "field": "repair_plan",
            "claim": analysis.get("repair_plan") or "",
            "evidence_type": evidence_type,
            "case_ids": case_ids,
            "reasoning": reasoning,
        },
        {
            "field": "spare_in_history",
            "claim": sorted((analysis.get("spare_in_history") or {}).keys()),
            "evidence_type": "direct_evidence" if analysis.get("spare_in_history") else status,
            "case_ids": direct_ids,
            "reasoning": "历史备件只从可精确迁移物料名的证据中聚合。",
        },
    ]


def _attach_reasoning_contract(
    analysis: dict[str, Any],
    *,
    request: RequestPayload,
    evidence: HistoryEvidenceBuckets,
) -> dict[str, Any]:
    """Attach balanced-reasoning audit fields to an issue analysis payload."""

    enriched = dict(analysis)
    status = _evidence_status(evidence)
    blocking_uncertainties = _analogical_blocking_notes(evidence)
    needs_review = bool(blocking_uncertainties or status in {"weak", "insufficient", "conflicting"})
    # The public reasoning contract is generated deterministically. LLMs may
    # suggest richer reasoning, but those suggestions can vary in shape; keeping
    # the stable contract here prevents UI and downstream workflow drift.
    enriched["evidence_assessment"] = {
        "status": status,
        "direct_case_ids": _case_ids([item for item in evidence.supporting_cases if item.get("evidence_type") == "direct_evidence"]),
        "analogical_case_ids": _case_ids([item for item in evidence.supporting_cases if item.get("evidence_type") == "analogical_evidence"]),
        "cautionary_case_ids": _case_ids(evidence.weak_cases + evidence.conflicting_cases),
        "reason": "历史证据已按 direct/analogical/contextual/cautionary 用途分层。",
    }
    enriched["fault_atom_analyses"] = _fault_atom_analyses(request, evidence, enriched)
    enriched["claim_evidence"] = _claim_evidence_rows(enriched, evidence)
    enriched["decision_readiness"] = {
        "ready_for_auto_process": not needs_review,
        "needs_review": needs_review,
        "blocking_uncertainties": blocking_uncertainties,
    }
    return enriched


def _llm_issue_payload(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    evidence: HistoryEvidenceBuckets,
    seed: dict[str, Any],
    config: ServiceConfig,
    prompt_profile: str = "concise",
) -> dict[str, Any]:
    """Run the generic JSON LLM pipeline with Delta-owned issue payload.

    semantic-kernel-lite deliberately does not know Delta's issue-analysis DTO.
    Keep the repair request fields in this service layer and send the shared
    package a plain JSON payload.
    """

    payload = {
        "description": request.description,
        # Echo deterministic short fields at top level so a generic fake LLM can
        # satisfy the requested schema without embedding Delta-specific defaults
        # in semantic-kernel-lite.
        "confirmed_issue": seed.get("confirmed_issue") or "",
        "issue_type": seed.get("issue_type") or "",
        "repair_plan": seed.get("repair_plan") or "",
        "context": {
            "supporting_cases": evidence.supporting_cases,
            "weak_cases": evidence.weak_cases,
            "conflicting_cases": evidence.conflicting_cases,
            "fault_atoms": evidence.fault_atoms,
            "case_portfolio": evidence.case_portfolio,
            "similar_cases": evidence.supporting_cases,
            "car_info": car_info,
            "analysis_rules": {
                "supporting_cases_policy": "Use supporting_cases as primary evidence.",
                "analogical_evidence_policy": "Use analogical evidence for repair-pattern reasoning, severity, and staffing; do not transfer direction-sensitive material codes.",
                "weak_cases_policy": "Use weak_cases only as cautionary context; do not copy their materials into the final repair plan.",
                "conflicting_cases_policy": "Use conflicting_cases only for risk notes.",
                "material_policy": "Do not invent material codes. recommended_spares may reference names from direct evidence only unless explicitly marked category_only for human review.",
                "output_level": config.open_analysis.issue_analysis.summary_output_level,
            },
        },
        "similar_cases": evidence.supporting_cases,
    }
    return JsonAnalysisPipeline(llm_client(config)).analyze(
        task="issue_analysis",
        payload=payload,
        system_prompt=_issue_system_prompt(prompt_profile),
        response_schema=_issue_response_schema(prompt_profile),
    )


def _issue_system_prompt(prompt_profile: str) -> str:
    """Return the profile-specific business prompt for issue analysis."""

    common = (
        "你是矿用防爆电动车售后故障分析助手。你的任务是基于当前售后请求、车辆档案、矿点档案、"
        "规则 seed 和历史案例证据，形成可用于后续物料匹配和派工方案生成的结构化故障分析结论。"
        "必须只返回 JSON object，不要 Markdown，不要输出思考过程。"
        "结论必须基于当前请求和 evidence portfolio。direct_evidence 可支持确定结论；"
        "analogical_evidence 可支持维修模式、严重程度和人员经验，但不能直接迁移方向敏感物料编码。"
        "weak/contextual/cautionary/conflicting evidence 只能用于提醒不确定性。"
        "需区分 confirmed、probable、needs_on_site_check，并在证据不足时写成先检查确认后维修/更换。"
        "维修动作应按安全隔离、现场诊断、拆检/更换、静态测试、低速/负载测试、验收回填的顺序组织。"
        "涉及停运、安全、电池、高压、制动、转向、驱动、通讯时必须提高风险提示。"
        "不得编造物料编码、售后申请单号、库存、价格、人员或日期信息。"
    )
    if str(prompt_profile).strip().lower() == "diagnostic":
        return (
            common
            + " 输出应包含证据说明、风险摘要和需要人工复核的原因，方便调度员审查。"
            + " confirmed_issue 和 repair_plan 仍需保持面向调度台的简洁表达。"
        )
    return (
        common
        + " 输出应简洁，confirmed_issue 用一句话概括，repair_plan 只给必要维修动作。"
        + " 中间分析不要塞进最终短字段，可放在 evidence_notes 或 risk_summary。"
    )


def _issue_response_schema(prompt_profile: str) -> dict[str, Any]:
    """Return the JSON contract requested from issue-analysis LLMs."""

    properties: dict[str, Any] = {
        "confirmed_issue": {"type": "string"},
        "issue_type": {"type": "string"},
        "repair_plan": {"type": "string"},
        "recommended_spares": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "code": {"type": "string"},
                    "quantity": {"type": "number"},
                    "source": {"type": "string"},
                },
            },
        },
        "confidence": {"type": ["number", "string", "object"]},
        "issue_confidence": {"type": "string"},
        "issue_status": {"type": "string"},
        "needs_review": {"type": "boolean"},
        "evidence_assessment": {"type": "object"},
        "fault_atom_analyses": {"type": "array", "items": {"type": "object"}},
        "claim_evidence": {"type": "array", "items": {"type": "object"}},
        "decision_readiness": {"type": "object"},
        "evidence_case_ids": {"type": "array", "items": {"type": "string"}},
        "evidence_notes": {"type": "array", "items": {"type": "string"}},
        "risk_summary": {"type": "string"},
        "risk_flags": {"type": "array", "items": {"type": "object"}},
        "evidence_used": {"type": "array", "items": {"type": "object"}},
        "uncertainties": {"type": "array", "items": {"type": "string"}},
    }
    if str(prompt_profile).strip().lower() == "diagnostic":
        properties["review_reasons"] = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "object",
        "required": ["confirmed_issue", "issue_type", "repair_plan", "confidence", "needs_review"],
        "properties": properties,
    }


def _stringify_summary(value: Any) -> str:
    """Return a compact human-readable summary from common LLM JSON shapes."""

    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "；".join(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, dict):
        for key in ("plan", "steps", "items", "summary", "final_conclusion", "diagnosis"):
            if key in value:
                rendered = _stringify_summary(value.get(key))
                if rendered:
                    return rendered
        return "；".join(f"{key}:{_stringify_summary(item)}" for key, item in value.items() if _stringify_summary(item))
    return str(value).strip() if value not in {None, ""} else ""


def _recommended_spares(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize recommended spare arrays without inventing missing codes."""

    raw = payload.get("recommended_spares") or payload.get("suggested_spares") or []
    if not isinstance(raw, list):
        return []
    rows: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "name": item.get("name") or item.get("parts_name") or "",
                "code": item.get("code") or item.get("parts_code") or "",
                "quantity": item.get("quantity") or 1,
                "source": item.get("source") or item.get("evidence_source") or "",
            }
        )
    return rows


def _is_present(value: Any) -> bool:
    """Return whether a provider field carries content without hashing it."""

    return value is not None and value != ""


def _normalize_llm_analysis(llm_payload: dict[str, Any], *, seed: dict[str, Any]) -> dict[str, Any]:
    """Convert provider-specific issue JSON into a stable business contract.

    The prompt asks for JSON, but real models still vary field names. This
    function intentionally accepts a small set of known shapes and falls back to
    the deterministic seed when a value is missing. It avoids model-specific
    parsing elsewhere in the service.
    """

    confirmed_issue = (
        _stringify_summary(llm_payload.get("confirmed_issue"))
        or _stringify_summary(llm_payload.get("fault_summary"))
        or _stringify_summary(llm_payload.get("problem_summary"))
        or _stringify_summary(llm_payload.get("reported_faults"))
        or seed.get("confirmed_issue")
        or ""
    )
    repair_plan = (
        _stringify_summary(llm_payload.get("repair_plan"))
        or _stringify_summary(llm_payload.get("recommended_repair_plan"))
        or _stringify_summary(llm_payload.get("final_conclusion"))
        or seed.get("repair_plan")
        or ""
    )
    issue_type = (
        _stringify_summary(llm_payload.get("issue_type"))
        or _stringify_summary(llm_payload.get("fault_type"))
        or seed.get("issue_type")
        or "待确认"
    )
    confidence = llm_payload.get("confidence")
    if isinstance(confidence, str):
        confidence = {"高": 0.9, "high": 0.9, "中": 0.6, "medium": 0.6, "低": 0.3, "low": 0.3}.get(confidence.strip().lower(), confidence)
    return {
        "confirmed_issue": confirmed_issue,
        "issue_type": issue_type,
        "repair_plan": repair_plan,
        "recommended_spares": _recommended_spares(llm_payload),
        # Real model gateways may return structured confidence such as
        # {"level": "high", "score": 0.9}; compare without set membership so
        # dict/list values do not raise "unhashable type" during normalization.
        "confidence": confidence if _is_present(confidence) else None,
        "needs_review": bool(llm_payload.get("needs_review", False)),
    }


def _merge_llm_short_fields(seed: dict[str, Any], llm_payload: dict[str, Any]) -> dict[str, Any]:
    """Merge normalized stable short fields into the business-facing analysis."""

    analysis = dict(seed)
    normalized = _normalize_llm_analysis(llm_payload, seed=seed)
    for key in ("confirmed_issue", "issue_type", "repair_plan"):
        if normalized.get(key):
            analysis[key] = normalized[key]
    analysis["normalized_llm_analysis"] = normalized
    # Some model responses use richer schemas; keep a short summary available
    # without forcing the full raw payload into the default UI fields.
    if normalized.get("confirmed_issue"):
        analysis["llm_summary"] = normalized["confirmed_issue"]
    if llm_payload.get("risk_summary"):
        analysis["risk_summary"] = llm_payload["risk_summary"]
    suggestions = {
        key: llm_payload[key]
        for key in ("evidence_assessment", "fault_atom_analyses", "claim_evidence", "decision_readiness", "evidence_notes", "review_reasons")
        if llm_payload.get(key)
    }
    if suggestions:
        analysis["llm_reasoning_suggestions"] = suggestions
    return analysis


def _llm_error_payload(error: Exception) -> dict[str, Any]:
    """Return a serializable trace payload for non-fatal issue LLM failures."""

    return {"type": type(error).__name__, "message": str(error)}


def run_issue_stage(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    evidence: HistoryEvidenceBuckets,
    config: ServiceConfig,
    manifest: ArtifactManifest,
) -> IssueStageResult:
    """Run the configured issue-analysis mode."""

    stage_config = config.open_analysis.issue_analysis
    mode = stage_config.mode
    seed = _deterministic_analysis(request=request, car_info=car_info, evidence=evidence)
    artifacts: dict[str, Any] = {}
    analysis = dict(seed)
    issue_seed_provider = "deterministic"
    issue_refinement_provider = "none"
    llm_error: dict[str, Any] | None = None

    if mode == "local_model":
        # Local-model issue synthesis currently means deterministic synthesis
        # over local-model-filtered evidence. The trace makes that limitation
        # explicit while preserving the mode contract for future replacement.
        issue_seed_provider = "local_model_evidence_template"
    elif mode in {"textual_llm", "local_model_llm", "llm_only"}:
        try:
            llm_payload = _llm_issue_payload(request=request, car_info=car_info, evidence=evidence, seed=seed, config=config, prompt_profile=stage_config.prompt_profile)
            analysis = _merge_llm_short_fields(seed, llm_payload)
            issue_refinement_provider = config.llm.provider
            if stage_config.save_intermediate_steps:
                artifacts["llm_trace"] = {
                    "mode": mode,
                    "prompt_profile": stage_config.prompt_profile,
                    "steps": {
                        "request_normalization": {
                            "description": request.description,
                            "car_id": request.car_id,
                        },
                        "evidence_interpretation": evidence.to_dict(),
                        "issue_synthesis": llm_payload,
                        "normalized_issue_synthesis": analysis.get("normalized_llm_analysis"),
                        "decision_summary": {
                            "confirmed_issue": analysis.get("confirmed_issue"),
                            "issue_type": analysis.get("issue_type"),
                            "repair_plan": analysis.get("repair_plan"),
                        },
                    },
                }
                analysis["llm_trace"] = artifacts["llm_trace"]
            analysis["llm_analysis"] = llm_payload
        except Exception as error:
            if not config.llm.fallback_to_textual:
                raise
            llm_error = _llm_error_payload(error)
            # Keep the deterministic seed in `analysis`; it is safe to show in
            # the review UI and preserves the request lifecycle.
            manifest.warn(f"Issue LLM analysis failed; fell back to deterministic seed: {type(error).__name__}: {error}")
    elif mode != "textual_rule":
        manifest.warn(f"Unknown issue mode `{mode}`; fell back to textual_rule.")

    analysis = _attach_reasoning_contract(analysis, request=request, evidence=evidence)

    trace = {
        "issue_analysis_mode": mode,
        "issue_seed_provider": issue_seed_provider,
        "issue_refinement_provider": issue_refinement_provider,
        "issue_execution_style": "deterministic_guardrail_llm_refinement" if mode in {"textual_llm", "local_model_llm", "llm_only"} else issue_seed_provider,
        "issue_context_supporting_count": len(evidence.supporting_cases),
        "issue_context_weak_count": len(evidence.weak_cases),
        "issue_context_conflict_count": len(evidence.conflicting_cases),
    }
    if issue_refinement_provider != "none":
        trace.update({"issue_llm_model": config.llm.model})
    if llm_error:
        trace["issue_llm_error"] = llm_error
    manifest.decide(f"Issue open stage `{mode}` used seed `{issue_seed_provider}` and refinement `{issue_refinement_provider}`.")
    return IssueStageResult(analysis=analysis, trace=trace, artifacts=artifacts)
