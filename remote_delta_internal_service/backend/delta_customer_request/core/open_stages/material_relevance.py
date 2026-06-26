"""Historical-material relevance stage for Delta open analysis.

History retrieval and issue analysis operate at the service-case level, while
material matching operates at the material-name level.  A single historical
service order may contain several unrelated fault repairs, so copying every
spare from every selected history case can pollute the current request.  This
module fills that gap by turning supporting history cases into material rows and
then selecting the rows that are actually relevant to the current request.

LLM-enabled modes use a bounded candidate-selection prompt over material rows.
Textual and fallback paths use conservative component overlap so the workflow
remains deterministic and reviewable when an LLM endpoint is unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from delta_customer_request.config import ServiceConfig
from delta_customer_request.core.history.reasoning import COMPONENT_TERMS, OPPOSITE_DIRECTIONS
from delta_customer_request.core.history.evidence_filter import HistoryEvidenceBuckets
from delta_customer_request.core.schemas import ArtifactManifest, RequestPayload
from semantic_kernel_lite.pipelines.candidate_selection import CandidateSelectionPipeline
from semantic_kernel_lite.types import SearchDocument

from .common import llm_client


@dataclass
class MaterialRelevanceStageResult:
    """Filtered historical material rows plus traceable audit output."""

    spare_in_history: dict[str, dict[str, Any]]
    relevance_rows: list[dict[str, Any]]
    trace: dict[str, Any]
    artifacts: dict[str, Any] = field(default_factory=dict)


def _request_terms(request: RequestPayload, evidence: HistoryEvidenceBuckets) -> set[str]:
    """Return component terms that describe the current request's material need."""

    text = request.description or ""
    terms = {term for term in COMPONENT_TERMS if term and term in text}
    for atom in evidence.fault_atoms:
        terms.update(str(term) for term in (atom.get("component_terms") or []) if str(term).strip())
        if atom.get("component"):
            terms.add(str(atom["component"]))
        terms.update(token for token in OPPOSITE_DIRECTIONS if token in str(atom.get("orientation") or atom.get("raw_text") or ""))
    return {term for term in terms if term}


def _candidate_rows(
    *,
    analysis: dict[str, Any],
    evidence: HistoryEvidenceBuckets,
) -> list[dict[str, Any]]:
    """Build one auditable candidate row per historical material line.

    Prefer row-level data from supporting history cases because it preserves the
    source case description and relation metadata.  If an injected/custom issue
    agent only provides ``analysis.spare_in_history``, keep that legacy shape as
    a fallback candidate source.
    """

    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for case_index, item in enumerate(evidence.supporting_cases):
        transferability = item.get("transferability") or {}
        evidence_type = item.get("evidence_type") or "legacy_ranked_evidence"
        if evidence_type not in {"direct_evidence", "analogical_evidence", "legacy_ranked_evidence"}:
            continue
        if transferability and transferability.get("can_transfer_material_names") not in {"exact", "category_only"}:
            continue
        for spare_index, (name, payload) in enumerate((item.get("spares") or {}).items()):
            if not str(name or "").strip() or not isinstance(payload, dict):
                continue
            key = (str(item.get("request_id") or case_index), str(name))
            if key in seen:
                continue
            seen.add(key)
            transfer_scope = transferability.get("can_transfer_material_names") or "exact"
            rows.append(
                {
                    "row_id": f"case{case_index}-spare{spare_index}",
                    "history_name": str(name),
                    "history_code": payload.get("code") or "",
                    "quantity": max(int(payload.get("quantity") or 1), 1),
                    "source_case_id": item.get("request_id") or "",
                    "case_description": item.get("description") or "",
                    "case_repair_plan": item.get("repair_plan") or "",
                    "evidence_type": evidence_type,
                    "relation_type": item.get("relation_type") or "",
                    "transfer_scope": transfer_scope,
                }
            )
    if rows:
        return rows

    for index, (name, payload) in enumerate((analysis.get("spare_in_history") or {}).items()):
        if not isinstance(payload, dict):
            continue
        rows.append(
            {
                "row_id": f"analysis-spare{index}",
                "history_name": str(name),
                "history_code": payload.get("code") or "",
                "quantity": max(int(payload.get("quantity") or 1), 1),
                "source_case_id": payload.get("source_case_id") or "",
                "case_description": "",
                "case_repair_plan": "",
                "evidence_type": payload.get("source_evidence_type") or "analysis_spare_in_history",
                "relation_type": "",
                "transfer_scope": payload.get("transfer_scope") or "exact",
            }
        )
    return rows


def _textual_decision(row: dict[str, Any], request_terms: set[str]) -> dict[str, Any]:
    """Classify one material row with conservative component overlap."""

    name = row.get("history_name") or ""
    matching_terms = sorted(term for term in request_terms if term in name)
    if row.get("evidence_type") == "direct_evidence" and row.get("relation_type") == "exact_history_replay":
        return {
            "decision": "include_exact",
            "confidence": 0.9,
            "reason": "当前请求与历史案例为精确复现，历史出库物料进入售后物料出库表匹配",
            "matching_terms": matching_terms,
        }
    if matching_terms:
        row_has_opposite_direction = any(
            direction in request_terms and OPPOSITE_DIRECTIONS[direction] in name
            for direction in OPPOSITE_DIRECTIONS
        )
        decision = (
            "include_analogical_review"
            if row_has_opposite_direction or row.get("transfer_scope") == "category_only"
            else "include_exact"
        )
        return {
            "decision": decision,
            "confidence": 0.72,
            "reason": (
                "历史物料名命中当前故障部件但方向相反，需要人工确认"
                if row_has_opposite_direction
                else f"历史物料名命中当前故障部件：{', '.join(matching_terms)}"
            ),
            "matching_terms": matching_terms,
        }
    return {
        "decision": "exclude_unrelated",
        "confidence": 0.55,
        "reason": "历史物料名未命中当前故障部件，保守排除，避免整单物料污染",
        "matching_terms": [],
    }


def _documents(rows: list[dict[str, Any]]) -> list[SearchDocument]:
    """Convert material relevance rows into bounded LLM candidate documents."""

    return [
        SearchDocument(
            id=row["row_id"],
            # Keep the selectable text focused on this material row.  Case
            # context stays in metadata so a history description mentioning
            # another fault cannot make an unrelated material row look relevant.
            text=f"{row.get('history_name') or ''} {row.get('history_code') or ''}",
            metadata=row,
        )
        for row in rows
    ]


def _run_relevance_llm(
    *,
    request: RequestPayload,
    rows: list[dict[str, Any]],
    candidates: list[SearchDocument],
    request_terms: set[str],
    config: ServiceConfig,
) -> dict[str, Any]:
    """Ask the configured LLM to select relevant historical material rows."""

    return CandidateSelectionPipeline(llm_client(config)).select(
        query=request.description,
        candidates=candidates,
        rules={
            "task": "historical_material_relevance",
            "instruction": (
                "Select only material row ids that are truly needed for the current repair request. "
                "Do not invent material names, material codes, quantities, or row ids. "
                "Exclude materials that belong to other faults in the same historical service order. "
                "If multiple material rows represent the same current repair need with different specs/codes, "
                "select only the best-supported primary row."
            ),
            "current_request": {"description": request.description, "component_terms": sorted(request_terms)},
            "material_rows": rows,
            "selection_policy": {
                "allowed_ids": [item.id for item in candidates],
                "low_confidence_behavior": "return needs_review=true and select only rows that are clearly relevant",
            },
        },
        system_prompt=_material_relevance_prompt(),
        response_schema=_material_relevance_schema(),
    )


def _material_relevance_prompt() -> str:
    """Return the Delta-owned prompt for historical material-row relevance."""

    return (
        "你是矿用防爆电动车售后历史物料相关性审查助手。你的任务是判断历史案例中的备件物料"
        "是否真的服务于当前故障和维修动作，而不是仅凭物料名称、车型或同一历史工单出现过就选择。"
        "只能从 candidates 的 id 中选择，不得编造物料名、编码、数量或售后申请单号。"
        "必须判断物料与 confirmed_issue、issue_type、repair_plan 是否存在维修因果关系。"
        "如果历史案例是一单多故障，只选择与当前请求部件、方向、症状或维修动作相关的物料行；"
        "同一历史单中的其他物料必须排除。若多条候选物料都对应同一个当前故障需求但规格/编码不同，"
        "只选择最有证据支持的一条，其余作为替代证据排除。方向相反但结构可类比的物料可以选择，"
        "但应在 reason 中说明需要人工确认。高风险子系统的潜在必要件可保留为需复核证据，不要直接删除。"
        "只返回 JSON object，不要 Markdown，不要输出思考过程。"
    )


def _material_relevance_schema() -> dict[str, Any]:
    """Return the expected JSON contract for material relevance selection."""

    return {
        "type": "object",
        "required": ["selected_ids", "confidence", "needs_review", "reason"],
        "properties": {
            "selected_ids": {"type": "array", "items": {"type": "string"}},
            "excluded_ids": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": ["number", "string", "object"]},
            "needs_review": {"type": "boolean"},
            "reason": {"type": "string"},
            "evidence": {"type": "array", "items": {"type": "string"}},
        },
    }


def _selected_ids(payload: dict[str, Any]) -> set[str]:
    """Normalize common LLM selected-id response shapes."""

    raw = (
        payload.get("selected_ids")
        or payload.get("selected_id")
        or payload.get("selected_candidate_ids")
        or payload.get("selected_candidates")
    )
    if isinstance(raw, list):
        return {str(item) for item in raw if str(item).strip()}
    if raw not in {None, ""}:
        return {str(raw)}
    return set()


def _row_payload(row: dict[str, Any], *, decision: str) -> dict[str, Any]:
    """Convert a selected relevance row into ``spare_in_history`` payload."""

    payload = {
        "code": row.get("history_code") or "",
        "quantity": max(int(row.get("quantity") or 1), 1),
        "source_case_id": row.get("source_case_id") or "",
        "source_evidence_type": row.get("evidence_type") or "material_relevance",
        "transfer_scope": row.get("transfer_scope") or "exact",
        "material_relevance_decision": decision,
    }
    if decision == "include_analogical_review" or payload["transfer_scope"] == "category_only":
        payload["transfer_scope"] = "category_only"
        payload["review_required"] = True
    return payload


def _material_need_key(row: dict[str, Any], request_terms: set[str]) -> str:
    """Return the current-request material need represented by one row.

    Multiple supporting history cases can carry alternative spares for the same
    current fault, for example two tire specifications.  They are useful as
    evidence, but only one primary historical material row should enter current
    vehicle matching for that repair need.
    """

    name = str(row.get("history_name") or "")
    component_terms = [term for term in request_terms if term in COMPONENT_TERMS and term in name]
    if component_terms:
        return sorted(component_terms, key=len, reverse=True)[0]
    return name


def _apply_decisions(
    rows: list[dict[str, Any]],
    decisions: dict[str, dict[str, Any]],
    *,
    request_terms: set[str],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Build filtered ``spare_in_history`` and row-level audit records."""

    selected: dict[str, dict[str, Any]] = {}
    audit_rows: list[dict[str, Any]] = []
    selected_need_keys: set[str] = set()
    for row in rows:
        decision = decisions.get(row["row_id"]) or {
            "decision": "exclude_unrelated",
            "confidence": 0.0,
            "reason": "未被相关性筛选选中",
            "matching_terms": [],
        }
        if decision["decision"] not in {"include_exact", "include_analogical_review"}:
            audit_rows.append({**row, **decision})
            continue
        need_key = _material_need_key(row, request_terms)
        if need_key in selected_need_keys:
            audit_rows.append(
                {
                    **row,
                    **decision,
                    "decision": "exclude_alternative",
                    "reason": "同一当前物料需求已有更靠前的历史物料证据，本行仅保留为替代审计证据",
                    "material_need_key": need_key,
                }
            )
            continue
        selected_need_keys.add(need_key)
        audit_rows.append({**row, **decision, "material_need_key": need_key})
        name = row["history_name"]
        if name in selected:
            selected[name]["quantity"] += max(int(row.get("quantity") or 1), 1)
        else:
            selected[name] = _row_payload(row, decision=decision["decision"])
    return selected, audit_rows


def _llm_error_payload(error: Exception) -> dict[str, Any]:
    """Return a trace-safe payload for non-fatal relevance LLM errors."""

    return {"type": type(error).__name__, "message": str(error)}


def run_material_relevance_stage(
    *,
    request: RequestPayload,
    analysis: dict[str, Any],
    evidence: HistoryEvidenceBuckets,
    config: ServiceConfig,
    manifest: ArtifactManifest,
) -> MaterialRelevanceStageResult:
    """Filter historical material rows before current-vehicle material matching.

    The stage follows ``open_analysis.material_matching.mode`` because it is a
    material-specific pre-filter.  LLM modes refine a textual baseline by
    selecting row ids from a bounded candidate list; LLM failure falls back to
    textual decisions and records a trace warning.
    """

    mode = config.open_analysis.material_matching.mode
    rows = _candidate_rows(analysis=analysis, evidence=evidence)
    request_terms = _request_terms(request, evidence)
    decisions = {row["row_id"]: _textual_decision(row, request_terms) for row in rows}
    provider = "textual_rule"
    llm_error: dict[str, Any] | None = None
    llm_payload: dict[str, Any] | None = None

    if mode in {"textual_llm", "local_model_llm", "llm_only"} and rows:
        candidates = _documents(rows)
        try:
            llm_payload = _run_relevance_llm(request=request, rows=rows, candidates=candidates, request_terms=request_terms, config=config)
            provider = config.llm.provider
            selected = _selected_ids(llm_payload)
            llm_reason = llm_payload.get("reason") or "LLM material relevance selection"
            for row in rows:
                if row["row_id"] in selected:
                    textual = decisions[row["row_id"]]
                    decision = "include_analogical_review" if row.get("transfer_scope") == "category_only" else "include_exact"
                    decisions[row["row_id"]] = {
                        "decision": decision,
                        "confidence": llm_payload.get("confidence"),
                        "reason": llm_reason,
                        "matching_terms": textual.get("matching_terms") or [],
                    }
                else:
                    decisions[row["row_id"]] = {
                        "decision": "exclude_unrelated",
                        "confidence": llm_payload.get("confidence"),
                        "reason": llm_reason,
                        "matching_terms": decisions[row["row_id"]].get("matching_terms") or [],
                    }
        except Exception as error:
            if not config.llm.fallback_to_textual:
                raise
            llm_error = _llm_error_payload(error)
            manifest.warn(f"Material relevance LLM failed; fell back to textual row filter: {type(error).__name__}: {error}")

    filtered_spares, audit_rows = _apply_decisions(rows, decisions, request_terms=request_terms)
    trace = {
        "material_relevance_mode": mode,
        "material_relevance_candidate_count": len(rows),
        "material_relevance_selected_count": len(filtered_spares),
        "material_relevance_seed_provider": "textual_rule",
        "material_relevance_refinement_provider": provider if provider != "textual_rule" else "none",
    }
    if llm_error:
        trace["material_relevance_llm_error"] = llm_error
    artifacts = {"material_relevance_llm_selection": llm_payload} if llm_payload else {}
    manifest.decide(
        f"Material relevance stage `{mode}` selected {trace['material_relevance_selected_count']} "
        f"of {trace['material_relevance_candidate_count']} historical material rows."
    )
    return MaterialRelevanceStageResult(
        spare_in_history=filtered_spares,
        relevance_rows=audit_rows,
        trace=trace,
        artifacts=artifacts,
    )
