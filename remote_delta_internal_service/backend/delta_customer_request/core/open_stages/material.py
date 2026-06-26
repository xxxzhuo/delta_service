"""Switchable material-matching stage for Delta open analysis.

The deterministic matcher remains the source of orderable/unknown materials.
LLM-enabled modes add a constrained review layer: they may recommend a candidate
for dispatcher review and may downgrade an otherwise matched row when candidate
evidence is weak, but they never invent orderable spares.  LLM review failures
are non-fatal by default because the review flag itself is already a safe
dispatcher-facing fallback.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from time import perf_counter
from typing import Any

from delta_customer_request.config import ServiceConfig
from delta_customer_request.core.material.spare_matcher import match_spares
from delta_customer_request.core.schemas import ArtifactManifest
from semantic_kernel_lite.pipelines.candidate_selection import CandidateSelectionPipeline
from semantic_kernel_lite.types import SearchDocument

from .common import embedding_provider, llm_client


@dataclass
class MaterialStageResult:
    """Material matching output with review flags and artifacts."""

    spare_required: dict[str, dict[str, Any]]
    spare_unknown: dict[str, dict[str, Any]]
    review_rows: list[dict[str, Any]]
    material_review_flags: list[dict[str, Any]]
    trace: dict[str, Any]
    artifacts: dict[str, Any] = field(default_factory=dict)


def _candidate_documents(row: dict[str, Any]) -> list[SearchDocument]:
    """Convert relevant material candidates into constrained LLM documents.

    The raw matcher keeps a full candidate list for audit, which can include
    weak textual overlaps.  LLM disambiguation receives the review-filtered
    subset so unrelated items do not pollute the prompt.  Document ids remain
    the original candidate indexes because normalized LLM selections map back
    into ``row["candidates"]``.
    """

    documents: list[SearchDocument] = []
    review_candidates = _review_candidates(row)
    for index, candidate in enumerate(row.get("candidates") or []):
        if not any(candidate is item or candidate == item for item in review_candidates):
            continue
        documents.append(
            SearchDocument(
                id=str(index),
                text=f"{candidate.get('parts_name') or ''} {candidate.get('parts_code') or ''}",
                metadata=candidate,
            )
        )
    return documents


def _ambiguity_flag(row: dict[str, Any], *, margin: float) -> dict[str, Any] | None:
    """Return an explicit review flag when material candidates are not decisive."""

    candidates = row.get("candidates") or []
    if not candidates:
        return None
    top = candidates[0]
    second = candidates[1] if len(candidates) > 1 else None
    top_score = float(top.get("score") or 0.0)
    second_score = float((second or {}).get("score") or 0.0)
    code_map_missing = row.get("status") == "matched_code_map_missing"
    close_candidates = bool(second and top_score - second_score <= margin)
    if not (code_map_missing or close_candidates):
        return None
    filtered = _review_candidates(row)
    return {
        "flag": "存在相似物料",
        "history_name": row.get("history_name") or "",
        "status": "ambiguous_similar_materials" if close_candidates else row.get("status"),
        "reason": row.get("reason") or "候选物料相似，需要人工确认",
        "top_candidates": filtered[:3],
        "recommended_action": "请人工确认",
    }


def _candidate_id_values(payload: dict[str, Any]) -> list[str]:
    """Read candidate ids from common provider-specific JSON shapes."""

    raw = (
        payload.get("selected_candidate_id")
        or payload.get("selected_id")
        or payload.get("selected_candidate_ids")
        or payload.get("selected_ids")
        or payload.get("selected_candidates")
    )
    if isinstance(raw, list):
        return [str(item) for item in raw if str(item) != ""]
    if raw not in {None, ""}:
        return [str(raw)]
    return []


def _normalize_candidate_selection(selection: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Normalize LLM material selection into one dispatcher-review shape."""

    candidate_ids = _candidate_id_values(selection)
    selected_id = candidate_ids[0] if candidate_ids else ""
    candidates = row.get("candidates") or []
    recommended = None
    if selected_id.isdigit():
        index = int(selected_id)
        if 0 <= index < len(candidates):
            recommended = candidates[index]
    return {
        "selected_candidate_id": selected_id,
        "candidate_ids": candidate_ids,
        "recommended_candidate": recommended,
        "needs_review": bool(selection.get("needs_review", True)),
        "confidence": selection.get("confidence"),
        "reason": selection.get("reason") or selection.get("rationale") or "",
        "evidence": selection.get("evidence") or selection.get("evidence_notes") or [],
        "provider": selection.get("provider"),
        "model": selection.get("model"),
        "trace": selection.get("trace") or {},
        "raw": selection,
    }


def _confidence_score(value: Any) -> float | None:
    """Return a comparable confidence score from common LLM shapes."""

    if isinstance(value, (int, float)):
        return max(0.0, min(1.0, float(value)))
    if isinstance(value, str):
        return {"高": 0.9, "high": 0.9, "中": 0.6, "medium": 0.6, "低": 0.3, "low": 0.3}.get(value.strip().lower())
    if isinstance(value, dict) and isinstance(value.get("score"), (int, float)):
        return max(0.0, min(1.0, float(value["score"])))
    return None


def _llm_review_requires_manual(row: dict[str, Any], *, min_confidence: float = 0.85) -> bool:
    """Return whether the LLM review should downgrade a matched material row."""

    review = row.get("llm_candidate_review")
    if not isinstance(review, dict):
        return False
    if review.get("needs_review") is True:
        return True
    confidence = _confidence_score(review.get("confidence"))
    return confidence is not None and confidence < min_confidence


def _unknown_payload_from_review_row(row: dict[str, Any], *, reason: str) -> dict[str, Any]:
    """Build a spare_unknown payload from an LLM-downgraded review row."""

    selected = row.get("selected_candidate") if isinstance(row.get("selected_candidate"), dict) else {}
    return {
        "code": selected.get("parts_code") or row.get("history_code") or "",
        "name": row.get("history_name") or "",
        "candidate_name": selected.get("parts_name") or "",
        "quantity": max(int(row.get("quantity") or 1), 1),
        "reason": reason,
        "best_score": selected.get("score"),
        "selected_candidate": selected,
        "llm_candidate_review": row.get("llm_candidate_review") or {},
    }


def _required_payload_from_review_row(row: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Build one spare_required item from a trusted matched review row."""

    selected = row.get("selected_candidate") if isinstance(row.get("selected_candidate"), dict) else {}
    code = str(selected.get("parts_code") or "").strip()
    if not code:
        return None
    return code, {
        "name": selected.get("parts_name") or row.get("history_name") or "",
        "quantity": max(int(row.get("quantity") or 1), 1),
        "new_code": selected.get("new_code") or code,
        "description": selected.get("description"),
        "match_evidence": {
            "history_name": row.get("history_name") or "",
            "history_code": row.get("history_code") or "",
            "score": round(float(selected.get("score") or 0.0), 4),
            "parts_sheet_code": code,
            "match_basis": selected.get("match_basis") or "name_similarity",
        },
    }


def _apply_llm_review_gate(
    *,
    review_rows: list[dict[str, Any]],
    spare_unknown: dict[str, dict[str, Any]],
    manifest: ArtifactManifest,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Apply material LLM review as a conservative downgrade gate.

    The LLM still cannot create orderable materials. It can only reject or
    require human review for a deterministic ``matched_ready`` row.  Rebuilding
    ``spare_required`` from surviving review rows also prevents a later risky
    row with the same code from overwriting a previously valid match.
    """

    rebuilt_required: dict[str, dict[str, Any]] = {}
    rebuilt_unknown = dict(spare_unknown)
    downgraded: list[dict[str, Any]] = []
    orderable_statuses = {"matched_ready", "matched_code_map_missing"}
    for row in review_rows:
        if row.get("status") == "matched_ready" and _llm_review_requires_manual(row):
            review = row.get("llm_candidate_review") or {}
            reason = "LLM 物料候选审查认为证据不足，需要人工确认"
            if review.get("reason"):
                reason = f"{reason}: {review['reason']}"
            row["status"] = "matched_llm_review_required"
            row["reason"] = reason
            row["final_status"] = "matched_review_required"
            history_name = row.get("history_name") or "未记录历史物料"
            rebuilt_unknown[history_name] = _unknown_payload_from_review_row(row, reason=reason)
            downgraded.append({"history_name": history_name, "reason": reason, "llm_candidate_review": review})
            continue
        if row.get("status") not in orderable_statuses:
            continue
        payload = _required_payload_from_review_row(row)
        if not payload:
            continue
        code, item = payload
        if row.get("status") == "matched_code_map_missing":
            item["code_map_missing"] = True
            item["review_required"] = True
            item["review_note"] = "一料多码映射缺失，已按最高相关性候选物料编码使用，需人工复核编码关系。"
            item["match_evidence"]["code_map_missing"] = True
        existing = rebuilt_required.get(code)
        if existing:
            existing["quantity"] = int(existing.get("quantity") or 0) + int(item.get("quantity") or 0)
            existing.setdefault("additional_match_evidence", []).append(item["match_evidence"])
        else:
            rebuilt_required[code] = item
    if downgraded:
        manifest.decide(f"Material LLM review downgraded {len(downgraded)} matched item(s) to human review.")
    return rebuilt_required, rebuilt_unknown, downgraded


def _review_candidates(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Return concise, relevant candidates for the first-screen review flag."""

    candidates = row.get("candidates") or []
    if not candidates:
        return []
    history_name = row.get("history_name") or ""
    history_code = row.get("history_code") or ""
    history_core = set()
    if "减震器" in history_name:
        history_core.add("减震器")
    if "摆臂" in history_name:
        history_core.add("摆臂")
    history_specs = set(re.findall(r"\d{4}[-－]?\d{5}", f"{history_name} {history_code}"))
    for value in (history_name, history_code):
        compact = re.sub(r"[^0-9]", "", str(value or ""))
        if len(compact) >= 9:
            history_specs.add(f"{compact[:4]}-{compact[4:9]}")

    relevant: list[dict[str, Any]] = []
    for candidate in candidates:
        name = candidate.get("parts_name") or ""
        code = candidate.get("parts_code") or ""
        shares_core = not history_core or any(term in name for term in history_core)
        shares_code = bool(history_code and history_code == code)
        candidate_text = f"{name} {code}".replace("－", "-")
        shares_spec = any(spec.replace("－", "-") in candidate_text for spec in history_specs)
        if shares_core or shares_code or shares_spec:
            relevant.append(candidate)
    return relevant or candidates[:1]


def _run_candidate_llm(row: dict[str, Any], config: ServiceConfig) -> dict[str, Any] | None:
    """Run constrained LLM candidate selection for one ambiguous material row."""

    documents = _candidate_documents(row)
    if not documents:
        return None
    return CandidateSelectionPipeline(llm_client(config)).select(
        query=row.get("history_name") or "",
        candidates=documents,
        rules={
            "task": "material_candidate_selection",
            "instruction": (
                "Select only from candidates. Do not invent parts codes. "
                "Return needs_review=true whenever candidate evidence is ambiguous, code-map data is missing, "
                "or confidence is below 0.85."
            ),
            "history_material": {
                "name": row.get("history_name") or "",
                "code": row.get("history_code") or "",
                "quantity": row.get("quantity") or 1,
                "status": row.get("status") or "",
                "reason": row.get("reason") or "",
            },
        },
        system_prompt=_material_selection_prompt(),
        response_schema=_material_selection_schema(),
    )


def _material_selection_prompt() -> str:
    """Return the business prompt for material candidate disambiguation."""

    return (
        "你是矿用防爆电动车售后物料候选审查助手。你的任务是在程序已检索出的当前车型物料候选中，"
        "选择最符合当前故障和维修动作的物料。只能从 candidates 中选择物料 id，不得编造物料名、编码、"
        "新编码、价格、库存或仓库。历史物料名、历史编码、候选物料名、候选编码、规格和维修动作必须共同判断。"
        "如果多个候选相似、候选不足、同名异件、编码映射缺失、方向/规格不确定或证据不足，必须返回 needs_review=true。"
        "一料多码缺失不阻断流程，但必须在 reason 或 evidence 中说明需要复核。"
        "只返回 JSON object，不要 Markdown，不要输出思考过程。"
    )


def _material_selection_schema() -> dict[str, Any]:
    """Return the JSON contract requested from material candidate LLMs."""

    return {
        "type": "object",
        "required": ["selected_candidate_id", "confidence", "needs_review", "reason"],
        "properties": {
            "selected_candidate_id": {"type": "string"},
            "confidence": {"type": ["number", "string", "object"]},
            "needs_review": {"type": "boolean"},
            "reason": {"type": "string"},
            "evidence": {"type": "array", "items": {"type": "string"}},
        },
    }


def _llm_error_payload(error: Exception) -> dict[str, Any]:
    """Return a serializable trace payload for non-fatal material LLM failures."""

    return {"type": type(error).__name__, "message": str(error)}


def _embedding_error_payload(error: Exception) -> dict[str, Any]:
    """Return trace-safe details for non-fatal local embedding diagnostics."""

    return {"type": type(error).__name__, "message": str(error)}


def _touch_embedding_provider(config: ServiceConfig) -> str:
    """Return the configured embedding provider name for local-model traceability."""

    provider = embedding_provider(config)
    return provider.provider_name


def run_material_stage(
    *,
    spare_in_history: dict[str, dict[str, Any]],
    parts_rows: list[dict[str, Any]],
    material_codes: dict[str, dict[str, Any]],
    config: ServiceConfig,
    manifest: ArtifactManifest,
    current_car_type: str | None = None,
    similar_cases: list[dict[str, Any]] | None = None,
    request_description: str | None = None,
) -> MaterialStageResult:
    """Run material matching under the configured open-stage mode.

    `request_description` is optional for backwards compatibility.  When
    present, review rows can distinguish functional equivalence from final
    orderability, for example explaining that a left-side historical part is a
    useful analogy for a right-side request but cannot transfer its code.
    """

    stage_config = config.open_analysis.material_matching
    mode = stage_config.mode
    spare_required, spare_unknown, review_rows = match_spares(
        spare_in_history=spare_in_history,
        parts_rows=parts_rows,
        material_codes=material_codes,
        config=config.to_delta_workflow_config(),
        manifest=manifest,
        current_car_type=current_car_type,
        similar_cases=similar_cases,
        request_description=request_description,
    )

    artifacts: dict[str, Any] = {}
    material_review_flags = []
    llm_errors: list[dict[str, Any]] = []
    for row in review_rows:
        flag = _ambiguity_flag(row, margin=stage_config.ambiguity_margin)
        if flag and stage_config.mark_similar_materials:
            material_review_flags.append(flag)
            row["review_flag"] = flag
        if flag and mode in {"textual_llm", "local_model_llm", "llm_only"}:
            try:
                selection = _run_candidate_llm(row, config)
                if selection:
                    row["llm_candidate_selection"] = selection
                    row["llm_candidate_review"] = _normalize_candidate_selection(selection, row)
            except Exception as error:
                if not config.llm.fallback_to_textual:
                    raise
                error_payload = _llm_error_payload(error)
                row["llm_error"] = error_payload
                llm_errors.append({"history_name": row.get("history_name") or "", **error_payload})
                # The row remains in manual review with its deterministic
                # candidate list, so dispatchers still have actionable output.
                manifest.warn(
                    f"Material LLM review failed for `{row.get('history_name') or ''}`; "
                    f"kept deterministic review flag: {type(error).__name__}: {error}"
                )

    spare_required, spare_unknown, llm_review_downgrades = _apply_llm_review_gate(
        review_rows=review_rows,
        spare_unknown=spare_unknown,
        manifest=manifest,
    )

    material_candidate_provider = "textual_rule"
    material_disambiguation_provider = "none"
    embedding_error: dict[str, Any] | None = None
    embedding_touch_ms: float | None = None
    if mode in {"local_model", "local_model_llm"}:
        embedding_started_at = perf_counter()
        try:
            material_candidate_provider = _touch_embedding_provider(config)
        except Exception as error:
            embedding_error = _embedding_error_payload(error)
            material_candidate_provider = "textual_rule_fallback"
            # Material matching is still deterministic today; provider loading
            # is diagnostic trace only and must never invalidate a usable
            # matcher result.
            manifest.warn(
                f"Material embedding provider trace failed; kept deterministic material matching: "
                f"{type(error).__name__}: {error}"
            )
        finally:
            embedding_touch_ms = round((perf_counter() - embedding_started_at) * 1000, 2)
    if mode in {"textual_llm", "local_model_llm", "llm_only"}:
        material_disambiguation_provider = config.llm.provider

    if stage_config.save_candidate_trace:
        artifacts["material_matching_candidates"] = review_rows
        artifacts["material_review_flags"] = material_review_flags

    trace = {
        "material_matching_mode": mode,
        "material_candidate_provider": material_candidate_provider,
        "material_disambiguation_provider": material_disambiguation_provider,
        "material_execution_style": "rule_candidate_guardrail_llm_review" if mode in {"textual_llm", "local_model_llm", "llm_only"} else "rule_candidates",
        "material_review_flag_count": len(material_review_flags),
        "material_llm_error_count": len(llm_errors),
        "material_llm_review_downgrade_count": len(llm_review_downgrades),
    }
    if material_disambiguation_provider != "none":
        trace["material_llm_model"] = config.llm.model
    if embedding_error:
        trace["material_embedding_error"] = embedding_error
    if embedding_touch_ms is not None:
        trace["material_embedding_provider_touch_ms"] = embedding_touch_ms
    if llm_errors:
        trace["material_llm_errors"] = llm_errors
    if llm_review_downgrades:
        trace["material_llm_review_downgrades"] = llm_review_downgrades
    manifest.decide(f"Material open stage `{mode}` produced {len(material_review_flags)} review flag(s).")
    return MaterialStageResult(
        spare_required=spare_required,
        spare_unknown=spare_unknown,
        review_rows=review_rows,
        material_review_flags=material_review_flags,
        trace=trace,
        artifacts=artifacts,
    )
