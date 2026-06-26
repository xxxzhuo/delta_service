"""Switchable historical-retrieval stage for Delta open analysis.

The stage always produces ranked textual or local-model evidence first.  LLM
audits are optional refinements over that bounded evidence list and are guarded
so a transient API/network failure does not turn a processable request into a
hard backend failure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from delta_customer_request.config import ServiceConfig
from delta_customer_request.core.history.evidence_filter import HistoryEvidenceBuckets, bucket_history_evidence
from delta_customer_request.core.history.search import rank_history_cases
from delta_customer_request.core.history.similarity import extract_fault_text
from delta_customer_request.core.schemas import ArtifactManifest, RequestPayload
from semantic_kernel_lite.pipelines.candidate_selection import CandidateSelectionPipeline
from semantic_kernel_lite.pipelines.semantic_search import SemanticSearchPipeline
from semantic_kernel_lite.types import SearchDocument

from .common import embedding_provider, llm_client


@dataclass
class HistoryStageResult:
    """Ranked and bucketed historical evidence for downstream stages."""

    similar_cases: list[dict[str, Any]]
    evidence: HistoryEvidenceBuckets
    trace: dict[str, Any]
    artifacts: dict[str, Any] = field(default_factory=dict)


def _history_document(item: dict[str, Any]) -> SearchDocument:
    """Convert a historical row into a semantic-search document."""

    material_text = " ".join(str(name) for name in (item.get("spares") or {}))
    text = " ".join(
        str(value or "")
        for value in (
            item.get("description"),
            item.get("issue_type"),
            item.get("repair_plan"),
            material_text,
            item.get("car_type"),
        )
    )
    return SearchDocument(id=str(item.get("request_id") or id(item)), text=text, metadata=item)


def _enrich_result(item: dict[str, Any], *, score: float, request: RequestPayload, car_info: dict[str, Any]) -> dict[str, Any]:
    """Add workflow ranking flags to one retrieved history row."""

    enriched = dict(item)
    enriched["similarity"] = score
    enriched["same_entity"] = bool(car_info.get("entity_id")) and item.get("entity_id") == car_info.get("entity_id")
    enriched["same_type"] = item.get("car_type") == car_info.get("car_type")
    enriched["same_service_suspension"] = item.get("service_suspension") == request.service_suspension
    return enriched


def _semantic_rank(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    history_cases: list[dict[str, Any]],
    config: ServiceConfig,
    manifest: ArtifactManifest,
) -> list[dict[str, Any]]:
    """Rank history with a semantic/textual hybrid candidate pool.

    Embedding search is useful for paraphrases, but exact historical replays can
    still fall outside a small semantic top-k. To keep local-model retrieval
    safe for deterministic service work, the semantic candidate pool is merged
    with the legacy textual top candidates before final reranking.
    """

    textual_ranked = _textual_rank(
        request=request,
        car_info=car_info,
        history_cases=history_cases,
        config=config,
        manifest=manifest,
    )
    candidate_limit = max(config.open_analysis.history_retrieval.top_k_raw, config.semantic.top_k_history)
    candidate_rows = textual_ranked[:candidate_limit]
    documents = [_history_document(item) for item in candidate_rows]
    fault_text = extract_fault_text(request.description)
    query = " ".join(str(value or "") for value in (fault_text, car_info.get("car_type"), car_info.get("customer_name")))
    provider = embedding_provider(config)
    semantic_results = SemanticSearchPipeline(provider).search(query, documents, top_k=min(config.semantic.top_k_history, len(documents)))
    combined: dict[str, dict[str, Any]] = {}
    for result in semantic_results:
        item = _enrich_result(result.document.metadata, score=result.score, request=request, car_info=car_info)
        item["_semantic_score"] = result.score
        combined[str(item.get("request_id") or id(item))] = item

    for item in candidate_rows:
        key = str(item.get("request_id") or id(item))
        existing = combined.get(key)
        if existing:
            existing["_textual_score"] = item.get("similarity")
        else:
            merged = dict(item)
            merged["_textual_score"] = item.get("similarity")
            combined[key] = merged

    def hybrid_score(item: dict[str, Any]) -> float:
        """Prioritize strong deterministic matches, then semantic similarity."""

        textual_score = float(item.get("_textual_score") or 0.0)
        semantic_score = float(item.get("_semantic_score") or 0.0)
        if textual_score >= 0.85:
            return 2.0 + textual_score
        return max(semantic_score, textual_score)

    ranked_raw = sorted(
        combined.values(),
        key=hybrid_score,
        reverse=True,
    )
    ranked = [
        _enrich_result(item, score=hybrid_score(item) if hybrid_score(item) < 2.0 else float(item.get("_textual_score") or 0.0), request=request, car_info=car_info)
        for item in ranked_raw
    ]
    for item in ranked:
        item.pop("_semantic_score", None)
        item.pop("_textual_score", None)
    return ranked[: config.matching.max_similar_records]


def _textual_rank(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    history_cases: list[dict[str, Any]],
    config: ServiceConfig,
    manifest: ArtifactManifest,
) -> list[dict[str, Any]]:
    """Rank history with the legacy deterministic textual scorer."""

    return rank_history_cases(
        request=request,
        car_info=car_info,
        history_cases=history_cases,
        config=config.to_delta_workflow_config(),
        manifest=manifest,
    )


def _llm_audit(query: str, ranked_cases: list[dict[str, Any]], config: ServiceConfig) -> dict[str, Any]:
    """Ask the configured LLM to select evidence from a bounded candidate list."""

    documents = [
        SearchDocument(
            id=str(item.get("request_id") or index),
            text=str(item.get("description") or ""),
            metadata={
                "request_id": item.get("request_id"),
                "issue_type": item.get("issue_type"),
                "repair_plan": item.get("repair_plan"),
                "similarity": item.get("similarity"),
                "same_entity": item.get("same_entity"),
                "evidence_type": item.get("evidence_type"),
                "relation_type": item.get("relation_type"),
                "transferability": item.get("transferability") or {},
                "spares": item.get("spares") or {},
            },
        )
        for index, item in enumerate(ranked_cases)
    ]
    return CandidateSelectionPipeline(llm_client(config)).select(
        query=query,
        candidates=documents,
        rules={
            "task": "history_evidence_audit",
            "instruction": (
                "Select only history case ids that directly support the request. "
                "Do not invent request ids. Mark weak or direction-conflicting cases as excluded."
            ),
            "selection_policy": {
                "allowed_ids": [document.id for document in documents],
                "minimum_confidence_to_apply": 0.65,
                "low_confidence_behavior": "return needs_review=true and leave selected_ids empty or low confidence",
            },
            "evidence_policy": {
                "direct_evidence": "May support issue and repair-plan conclusions.",
                "analogical_evidence": "May support repair patterns, staffing, or severity; do not transfer direction-sensitive material codes.",
                "contextual_evidence": "Use only for background or risk notes.",
                "non_applicable": "Do not select.",
            },
        },
        system_prompt=_history_selection_prompt(),
        response_schema=_history_selection_schema(),
    )


def _history_selection_prompt() -> str:
    """Return the business prompt for LLM-assisted history evidence selection."""

    return (
        "你是矿用防爆电动车售后历史案例审计助手。你的任务不是简单判断文本相似，"
        "而是从候选历史案例中筛选对当前故障诊断、维修方案、备件判断有实际参考价值的证据。"
        "只能从用户提供的 candidates 中选择售后申请单号，不得编造单号、故障、物料或维修方案。"
        "需要综合判断故障表现、子系统/故障链路、车型、车架号、是否停运、是否安全问题、"
        "历史维修方案是否可迁移、历史备件是否对当前维修动作有参考价值。"
        "你需要判断每条候选是 direct_evidence、analogical_evidence、contextual_evidence 还是 non_applicable。"
        "左/右、前/后等方向差异不应自动排除：若属于镜像件或同结构件，可作为 analogical_evidence 支持维修模式，"
        "但不能直接迁移方向敏感物料编码。只有泛化症状重合且部件/机制不同的案例才应排除。"
        "reason/evidence_notes 要说明可迁移部分和限制，不要输出思考过程。只返回 JSON，不要输出 Markdown。"
    )


def _history_selection_schema() -> dict[str, Any]:
    """Return the expected JSON contract for history LLM selection."""

    return {
        "type": "object",
        "required": ["selected_ids", "confidence", "needs_review", "reason"],
        "properties": {
            "selected_ids": {"type": "array", "items": {"type": "string"}},
            "excluded_ids": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "needs_review": {"type": "boolean"},
            "reason": {"type": "string"},
            "evidence_notes": {"type": "array", "items": {"type": "string"}},
        },
    }


def _candidate_id_values(payload: dict[str, Any]) -> list[str]:
    """Read selected candidate ids from common LLM JSON shapes."""

    raw = (
        payload.get("selected_ids")
        or payload.get("selected_candidate_ids")
        or payload.get("selected_candidates")
        or payload.get("selected_id")
        or payload.get("selected_candidate_id")
    )
    if isinstance(raw, list):
        return [str(item) for item in raw if str(item).strip()]
    if raw not in {None, ""}:
        return [str(raw)]
    return []


def _confidence_score(payload: dict[str, Any]) -> float:
    """Normalize numeric/string confidence into a conservative 0-1 score."""

    confidence = payload.get("confidence")
    if isinstance(confidence, (int, float)):
        return max(0.0, min(1.0, float(confidence)))
    if isinstance(confidence, str):
        return {"高": 0.9, "high": 0.9, "中": 0.6, "medium": 0.6, "低": 0.3, "low": 0.3}.get(confidence.strip().lower(), 0.0)
    if isinstance(confidence, dict):
        score = confidence.get("score")
        if isinstance(score, (int, float)):
            return max(0.0, min(1.0, float(score)))
    return 0.0


def _apply_llm_history_audit(
    evidence: HistoryEvidenceBuckets,
    *,
    ranked_context: list[dict[str, Any]],
    llm_result: dict[str, Any],
    min_confidence: float = 0.65,
) -> tuple[HistoryEvidenceBuckets, dict[str, Any]]:
    """Apply a high-confidence LLM history selection without inventing evidence.

    The LLM is allowed to choose only from the already ranked candidate context.
    Low-confidence selections, unknown ids, and conflict-only selections are not
    applied; deterministic buckets remain the safe fallback.
    """

    selected_ids = _candidate_id_values(llm_result)
    confidence = _confidence_score(llm_result)
    context_by_id = {str(item.get("request_id") or ""): item for item in ranked_context}
    conflict_ids = {str(item.get("request_id") or "") for item in evidence.conflicting_cases}
    valid_ids = [item_id for item_id in selected_ids if item_id in context_by_id and item_id not in conflict_ids]
    ignored_ids = [item_id for item_id in selected_ids if item_id not in valid_ids]
    application_trace = {
        "selected_ids": selected_ids,
        "valid_selected_ids": valid_ids,
        "ignored_ids": ignored_ids,
        "confidence": confidence,
        "applied": False,
        "reason": "",
        "fault_atoms": evidence.fault_atoms,
        "case_portfolio": evidence.case_portfolio,
    }
    if confidence < min_confidence:
        application_trace["reason"] = "LLM confidence below application threshold."
        return evidence, application_trace
    if not valid_ids:
        application_trace["reason"] = "LLM did not select any valid non-conflicting candidate id."
        return evidence, application_trace

    selected_set = set(valid_ids)
    supporting = [context_by_id[item_id] for item_id in valid_ids]
    weak_by_id: dict[str, dict[str, Any]] = {
        str(item.get("request_id") or ""): item
        for item in [*evidence.weak_cases, *evidence.supporting_cases]
        if str(item.get("request_id") or "") not in selected_set and str(item.get("request_id") or "") not in conflict_ids
    }
    for item in ranked_context:
        item_id = str(item.get("request_id") or "")
        if item_id and item_id not in selected_set and item_id not in conflict_ids:
            weak_by_id.setdefault(item_id, item)
    application_trace["applied"] = True
    application_trace["reason"] = "Applied high-confidence LLM-selected supporting history ids."
    return (
        HistoryEvidenceBuckets(
            supporting_cases=supporting,
            weak_cases=list(weak_by_id.values()),
            conflicting_cases=evidence.conflicting_cases,
            fault_atoms=evidence.fault_atoms,
            case_portfolio=evidence.case_portfolio,
        ),
        application_trace,
    )


def _llm_error_payload(error: Exception) -> dict[str, Any]:
    """Return a serializable trace payload for non-fatal LLM audit failures."""

    return {"type": type(error).__name__, "message": str(error)}


def _semantic_error_payload(error: Exception) -> dict[str, Any]:
    """Return trace-safe details for non-fatal local-model retrieval failures."""

    return {"type": type(error).__name__, "message": str(error)}


def _llm_ranked_context(ranked: list[dict[str, Any]], evidence: HistoryEvidenceBuckets, *, limit: int) -> list[dict[str, Any]]:
    """Return ranked context rows enriched with portfolio metadata for LLM audit."""

    enriched_by_id = {
        str(item.get("request_id") or ""): item
        for item in [*evidence.supporting_cases, *evidence.weak_cases, *evidence.conflicting_cases]
        if str(item.get("request_id") or "")
    }
    context: list[dict[str, Any]] = []
    for item in ranked[:limit]:
        item_id = str(item.get("request_id") or "")
        context.append(enriched_by_id.get(item_id, item))
    return context


def run_history_stage(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    history_cases: list[dict[str, Any]],
    config: ServiceConfig,
    manifest: ArtifactManifest,
) -> HistoryStageResult:
    """Run the configured history retrieval mode and return bucketed evidence."""

    stage_config = config.open_analysis.history_retrieval
    mode = stage_config.mode
    artifacts: dict[str, Any] = {}

    semantic_error: dict[str, Any] | None = None
    if mode in {"local_model", "local_model_llm"}:
        try:
            ranked = _semantic_rank(request=request, car_info=car_info, history_cases=history_cases, config=config, manifest=manifest)
            provider = config.semantic.embedding_provider
            scale = "hybrid_semantic_textual_score"
        except Exception as error:
            semantic_error = _semantic_error_payload(error)
            # Local embedding/search is a ranking optimization. If the model is
            # missing or misconfigured, preserve the request lifecycle by using
            # the legacy ranker and make the degradation explicit in the trace.
            manifest.warn(
                f"History semantic retrieval failed; fell back to textual rank: "
                f"{type(error).__name__}: {error}"
            )
            ranked = _textual_rank(request=request, car_info=car_info, history_cases=history_cases, config=config, manifest=manifest)
            provider = "textual_fallback"
            scale = "textual_rule_score"
    else:
        ranked = _textual_rank(request=request, car_info=car_info, history_cases=history_cases, config=config, manifest=manifest)
        provider = "textual"
        scale = "textual_rule_score"

    ranked = ranked[: stage_config.top_k_raw]
    evidence = bucket_history_evidence(
        ranked,
        request_description=request.description,
        weak_case_delta=stage_config.weak_case_delta,
        top_k_context=stage_config.top_k_context,
        allow_conflict_cases_in_context=stage_config.allow_conflict_cases_in_context,
    )
    artifacts["history_case_portfolio"] = evidence.case_portfolio
    artifacts["history_fault_atoms"] = evidence.fault_atoms

    llm_result: dict[str, Any] | None = None
    llm_error: dict[str, Any] | None = None
    if mode in {"textual_llm", "local_model_llm", "llm_only"} and ranked:
        llm_context = _llm_ranked_context(ranked, evidence, limit=stage_config.top_k_context)
        try:
            llm_result = _llm_audit(request.description, llm_context, config)
            artifacts["history_llm_audit"] = llm_result
            evidence, llm_application = _apply_llm_history_audit(
                evidence,
                ranked_context=llm_context,
                llm_result=llm_result,
            )
            artifacts["history_llm_application"] = llm_application
        except Exception as error:
            if not config.llm.fallback_to_textual:
                raise
            llm_error = _llm_error_payload(error)
            # The ranked/bucketed evidence has already been produced, so the
            # request can continue with the safe deterministic evidence path.
            manifest.warn(f"History LLM audit failed; fell back to ranked evidence: {type(error).__name__}: {error}")

    trace = {
        "history_retrieval_mode": mode,
        "history_retrieval_provider": provider,
        "history_similarity_scale": scale,
        "history_execution_style": (
            "textual_guardrail_llm_selection"
            if mode in {"textual_llm", "llm_only"}
            else ("semantic_textual_guardrail_llm_selection" if mode == "local_model_llm" else ("semantic_ranked" if mode == "local_model" else "textual_ranked"))
        ),
        "history_top_k_raw": stage_config.top_k_raw,
        "history_top_k_context": stage_config.top_k_context,
        "history_supporting_count": len(evidence.supporting_cases),
        "history_weak_count": len(evidence.weak_cases),
        "history_conflict_count": len(evidence.conflicting_cases),
        "history_evidence_model": "portfolio",
        "history_fault_atom_count": len(evidence.fault_atoms),
        "history_case_portfolio_count": len(evidence.case_portfolio),
    }
    if llm_result:
        trace.update({"history_llm_provider": llm_result.get("provider"), "history_llm_model": llm_result.get("model")})
        if artifacts.get("history_llm_application"):
            trace["history_llm_application"] = artifacts["history_llm_application"]
    if semantic_error:
        trace["history_semantic_error"] = semantic_error
    if llm_error:
        trace["history_llm_error"] = llm_error
    manifest.decide(f"History open stage `{mode}` produced {len(evidence.supporting_cases)} supporting row(s).")
    return HistoryStageResult(similar_cases=ranked, evidence=evidence, trace=trace, artifacts=artifacts)
