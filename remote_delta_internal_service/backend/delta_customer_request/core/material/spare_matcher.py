"""Map historical spare evidence to current-vehicle spare requirements.

Historical repair rows are useful evidence, but they may come from a different
vehicle model than the current request.  This module therefore separates
automatic orderable matches from review-only candidates: exact historical codes
are used only when the model evidence is exact, while name-based matching keeps
candidate details so dispatchers can resolve ambiguous or code-map-missing
materials in the Ops review UI.

Balanced reasoning adds one more distinction: a historical material can be a
functional or analogical hint without being orderable.  Review rows therefore
now expose normalized material terms, candidate clusters, and final orderability
status while keeping the legacy `spare_required`/`spare_unknow` contract.
"""

from __future__ import annotations

import re
from typing import Any

from ..config import WorkflowConfig
from ..history.similarity import normalize_token_text, similarity_score
from ..schemas import ArtifactManifest


SPEC_PATTERN = re.compile(r"\d{4}[-－]?\d{5}")
OPPOSITE_MODIFIERS = {
    "左": "右",
    "右": "左",
    "上": "下",
    "下": "上",
    "前": "后",
    "后": "前",
}
CORE_TERMS = ("减震器", "摆臂", "球头", "油封", "轮胎", "大灯", "灯", "线束", "电池", "制动", "转向", "雨刷", "玻璃")


def _normalize_code(value: Any) -> str:
    """Normalize material codes for exact lookup without changing semantics."""

    return re.sub(r"\s+", "", str(value or "")).upper()


def _meaningful_material_token(value: Any) -> str:
    """Return material text without placeholder punctuation."""

    return re.sub(r"[^0-9a-zA-Z一-龥]+", "", str(value or "")).strip().lower()


def _history_quantity(payload: dict[str, Any], *, default: int = 1) -> int:
    """Return the historical material quantity while preserving explicit zero."""

    if "quantity" not in payload or payload.get("quantity") in {None, ""}:
        return default
    try:
        return int(payload.get("quantity") or 0)
    except (TypeError, ValueError):
        return default


def _is_valid_history_spare(history_name: str, history_payload: dict[str, Any]) -> bool:
    """Return whether historical material evidence is safe to match.

    This is a defensive backstop for dirty historical exports.  Source loaders
    should already remove placeholder rows, but matcher-level validation keeps a
    stray ``.`` or zero-quantity row from becoming a misleading unknown material
    candidate in the dispatcher UI.
    """

    if _history_quantity(history_payload, default=0) <= 0:
        return False
    return bool(_meaningful_material_token(history_name) or _meaningful_material_token(history_payload.get("code")))


def _extract_specs(*values: Any) -> set[str]:
    """Extract material spec fragments such as ``2901-00003`` from text/code."""

    specs: set[str] = set()
    for value in values:
        for match in SPEC_PATTERN.finditer(str(value or "")):
            raw = match.group(0).replace("－", "-")
            if "-" not in raw and len(raw) == 9:
                raw = f"{raw[:4]}-{raw[4:]}"
            specs.add(raw)
    return specs


def _modifiers(value: Any) -> set[str]:
    """Return directional modifiers that are safety-critical in part names."""

    text = str(value or "")
    return {modifier for modifier in OPPOSITE_MODIFIERS if modifier in text}


def _core_terms(value: Any) -> set[str]:
    """Return coarse domain terms shared by historical and current part names."""

    text = str(value or "")
    return {term for term in CORE_TERMS if term in text}


def _primary_core_term(value: Any) -> str:
    """Return the most specific known functional part term in text."""

    terms = sorted(_core_terms(value), key=len, reverse=True)
    return terms[0] if terms else ""


def _normalise_material_for_review(history_name: str, history_payload: dict[str, Any]) -> dict[str, Any]:
    """Return a dispatcher-facing normalized shape for one historical material."""

    text = f"{history_name} {history_payload.get('code') or ''}"
    assembly_level = "组件" if "组件" in history_name else ("总成" if "总成" in history_name else "")
    return {
        "functional_part": _primary_core_term(history_name),
        "assembly_level": assembly_level,
        "orientation": "".join(token for token in OPPOSITE_MODIFIERS if token in history_name),
        "spec_tokens": sorted(_extract_specs(text)),
        "code_tokens": [_normalize_code(history_payload.get("code"))] if _normalize_code(history_payload.get("code")) else [],
    }


def _semantic_relation_to_request(history_name: str, history_payload: dict[str, Any], request_description: str | None) -> dict[str, Any]:
    """Describe functional transfer from history material to current request."""

    if not request_description:
        relation = "same_family"
        reason = "当前请求描述未传入，按历史物料本身作为候选审查。"
    else:
        history_core = _core_terms(history_name)
        request_core = _core_terms(request_description)
        history_modifiers = _modifiers(history_name)
        request_modifiers = _modifiers(request_description)
        mirrored = any(OPPOSITE_MODIFIERS[token] in request_modifiers for token in history_modifiers)
        if history_core and request_core and history_core & request_core and mirrored:
            relation = "mirrored_equivalent"
            reason = "历史物料和当前请求属于镜像/对称功能件；功能需求可参考，但编码不可直接迁移。"
        elif history_core and request_core and history_core & request_core:
            relation = "exact"
            reason = "历史物料与当前请求共享核心功能件。"
        elif history_core or request_core:
            relation = "same_family"
            reason = "历史物料与当前请求可能属于相关功能族，需要结合候选物料表确认。"
        else:
            relation = "unrelated"
            reason = "未识别到可迁移的功能件关系。"
    return {
        "relation": relation,
        "can_transfer_functional_need": relation in {"exact", "mirrored_equivalent", "same_family"},
        "can_transfer_code": False if relation in {"mirrored_equivalent", "same_family", "unrelated"} else not bool(history_payload.get("review_required")),
        "reason": reason,
    }


def _candidate_cluster(candidates: list[dict[str, Any]], request_description: str | None) -> list[dict[str, Any]]:
    """Return concise candidate comparisons for dispatcher review."""

    request_core = _core_terms(request_description or "")
    request_modifiers = _modifiers(request_description or "")
    cluster: list[dict[str, Any]] = []
    for index, candidate in enumerate(candidates):
        name = candidate.get("parts_name") or ""
        candidate_core = _core_terms(name)
        candidate_modifiers = _modifiers(name)
        spec_tokens = sorted(_extract_specs(name, candidate.get("parts_code")))
        if request_modifiers and candidate_modifiers:
            orientation_match = "matches_request" if request_modifiers & candidate_modifiers else "differs_from_request"
        else:
            orientation_match = "unknown"
        cluster.append(
            {
                "candidate_id": str(index),
                "parts_name": name,
                "parts_code": candidate.get("parts_code") or "",
                "score": candidate.get("score") or 0,
                "functional_match": "strong" if request_core and candidate_core & request_core else ("unknown" if not request_core else "weak"),
                "orientation_match": orientation_match,
                "spec_match": "yes" if spec_tokens else "unknown",
                "code_map_status": "found" if candidate.get("material_code_found") else "missing",
                "llm_reason": "候选来自当前车型物料表；最终是否可下单仍需一料多码和库存规则确认。",
            }
        )
    return cluster


def _same_model(current_car_type: str | None, history_case: dict[str, Any]) -> bool:
    """Return whether current and historical model evidence is exactly usable."""

    current = normalize_token_text(current_car_type or "")
    historical = normalize_token_text(history_case.get("car_type") or "")
    return bool(current and historical and current == historical)


def _parts_by_code(parts_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Index current-vehicle parts rows by normalized code."""

    return {_normalize_code(row.get("code")): row for row in parts_rows if _normalize_code(row.get("code"))}


def _history_code_exact_model_match(
    *,
    history_name: str,
    history_payload: dict[str, Any],
    parts_rows: list[dict[str, Any]],
    current_car_type: str | None,
    similar_cases: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Use a historical code only when same-model evidence proves it applies."""

    history_code = _normalize_code(history_payload.get("code"))
    if not history_code:
        return None
    for case in similar_cases:
        if not _same_model(current_car_type, case):
            continue
        case_spare = (case.get("spares") or {}).get(history_name)
        if isinstance(case_spare, dict) and _normalize_code(case_spare.get("code")) == history_code:
            return _parts_by_code(parts_rows).get(history_code)
    return None


def _candidate_score(history_name: str, row: dict[str, Any], *, history_code: Any = "") -> float:
    """Score one current-sheet row with spec and direction guardrails."""

    row_name = row.get("name") or ""
    score = similarity_score(history_name, row_name)
    if _normalize_code(history_code) and _normalize_code(history_code) == _normalize_code(row.get("code")):
        score = max(score, 1.0)
    history_specs = _extract_specs(history_name)
    if history_code:
        history_specs |= _extract_specs(history_code)
    row_specs = _extract_specs(row_name, row.get("code"))
    if history_specs:
        if history_specs & row_specs:
            score = max(score, 0.96)
        elif row_specs:
            score -= 0.2

    history_modifiers = _modifiers(history_name)
    row_modifiers = _modifiers(row_name)
    conflicts = {modifier for modifier in history_modifiers if OPPOSITE_MODIFIERS[modifier] in row_modifiers}
    if conflicts:
        score -= 0.35

    history_core = _core_terms(history_name)
    row_core = _core_terms(row_name)
    if history_core and row_core and not (history_core & row_core):
        score -= 0.1
    return round(max(0.0, min(score, 1.0)), 4)


def _part_candidates(
    history_name: str,
    history_payload: dict[str, Any],
    parts_rows: list[dict[str, Any]],
    material_codes: dict[str, dict[str, Any]],
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Return ranked current-sheet candidates with code-map diagnostics."""

    candidates = []
    for row in parts_rows:
        code = str(row.get("code") or "").strip()
        score = _candidate_score(history_name, row, history_code=history_payload.get("code"))
        if score <= 0:
            continue
        code_info = material_codes.get(code)
        candidates.append(
            {
                "parts_name": row.get("name") or "",
                "parts_code": code,
                "score": score,
                "sheet": row.get("sheet") or "",
                "quantity": row.get("quantity") or 1,
                "material_code_found": bool(code_info),
                "new_code": code_info.get("new_code") if code_info else "",
                "description": code_info.get("description") if code_info else "",
                "_row": row,
                "_code_info": code_info,
            }
        )
    candidates.sort(key=lambda item: (float(item["score"]), 1 if item["material_code_found"] else 0), reverse=True)
    return candidates[:limit]


def _public_candidate(candidate: dict[str, Any] | None, *, basis: str = "name_similarity") -> dict[str, Any] | None:
    """Strip internal row objects from a candidate before returning it."""

    if not candidate:
        return None
    return {
        "parts_name": candidate.get("parts_name") or "",
        "parts_code": candidate.get("parts_code") or "",
        "score": candidate.get("score") or 0,
        "sheet": candidate.get("sheet") or "",
        "quantity": candidate.get("quantity") or 1,
        "material_code_found": bool(candidate.get("material_code_found")),
        "new_code": candidate.get("new_code") or "",
        "description": candidate.get("description") or "",
        "match_basis": basis,
    }


def _unknown_payload(
    *,
    history_name: str,
    history_payload: dict[str, Any],
    selected: dict[str, Any] | None,
    reason: str,
) -> dict[str, Any]:
    """Build the legacy-compatible unknown spare payload with richer evidence.

    The unknown material itself is the historical material under review. A weak
    current-sheet candidate is useful evidence, but using its name as the
    unknown material label makes unrelated low-score candidates look like the
    requested part in Ops summaries.
    """

    return {
        "code": (selected or {}).get("parts_code") or history_payload.get("code"),
        "name": history_name,
        "candidate_name": (selected or {}).get("parts_name"),
        "quantity": max(_history_quantity(history_payload), 0),
        "reason": reason,
        "best_score": round(float((selected or {}).get("score") or 0.0), 4),
        "selected_candidate": _public_candidate(selected),
    }


def match_spares(
    *,
    spare_in_history: dict[str, dict[str, Any]],
    parts_rows: list[dict[str, Any]],
    material_codes: dict[str, dict[str, Any]],
    config: WorkflowConfig,
    manifest: ArtifactManifest,
    current_car_type: str | None = None,
    similar_cases: list[dict[str, Any]] | None = None,
    request_description: str | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Build orderable spares, review-only spares, and matching diagnostics.

    The first two return values preserve the legacy service contract.  The third
    value is a dispatcher-facing audit list explaining whether each historical
    material was orderable, blocked by a missing code map, ambiguous, or too weak
    to trust.
    """

    spare_required: dict[str, dict[str, Any]] = {}
    spare_unknow: dict[str, dict[str, Any]] = {}
    review_rows: list[dict[str, Any]] = []
    similar_cases = similar_cases or []
    for history_name, history_payload in spare_in_history.items():
        if not _is_valid_history_spare(history_name, history_payload):
            manifest.warn(f"Skipped invalid historical spare evidence `{history_name}`.")
            continue
        exact_row = _history_code_exact_model_match(
            history_name=history_name,
            history_payload=history_payload,
            parts_rows=parts_rows,
            current_car_type=current_car_type,
            similar_cases=similar_cases,
        )
        candidates = _part_candidates(history_name, history_payload, parts_rows, material_codes)
        selected = None
        basis = "name_similarity"
        if exact_row:
            code = str(exact_row.get("code") or "").strip()
            code_info = material_codes.get(code)
            selected = {
                "parts_name": exact_row.get("name") or history_name,
                "parts_code": code,
                "score": 1.0,
                "sheet": exact_row.get("sheet") or "",
                "quantity": exact_row.get("quantity") or 1,
                "material_code_found": bool(code_info),
                "new_code": code_info.get("new_code") if code_info else "",
                "description": code_info.get("description") if code_info else "",
                "_row": exact_row,
                "_code_info": code_info,
            }
            basis = "history_code_exact_model"
        elif candidates:
            selected = candidates[0]

        public_candidates = [_public_candidate(candidate) for candidate in candidates]
        public_selected = _public_candidate(selected, basis=basis)
        review_row = {
            "history_name": history_name,
            "history_code": history_payload.get("code"),
            "quantity": max(_history_quantity(history_payload), 0),
            "status": "",
            "reason": "",
            "selected_candidate": public_selected,
            "candidates": [candidate for candidate in public_candidates if candidate],
            "normalized_history_material": _normalise_material_for_review(history_name, history_payload),
            "semantic_relation_to_request": _semantic_relation_to_request(history_name, history_payload, request_description),
            "candidate_cluster": _candidate_cluster([candidate for candidate in public_candidates if candidate], request_description),
            "final_status": "",
        }

        if not selected or float(selected.get("score") or 0.0) < config.material_match_threshold:
            reason = "物料名称未能在当前车型物料表中可靠匹配"
            review_row["status"] = "no_reliable_match"
            review_row["reason"] = reason
            review_row["final_status"] = "no_reliable_candidate"
            spare_unknow[history_name] = _unknown_payload(history_name=history_name, history_payload=history_payload, selected=selected, reason=reason)
            review_rows.append(review_row)
            continue

        if history_payload.get("transfer_scope") == "category_only" or history_payload.get("review_required"):
            reason = "历史物料来自类比证据，只能作为功能件类别提示，需要人工确认当前车型方向/规格和编码"
            review_row["status"] = "matched_review_required"
            review_row["reason"] = reason
            review_row["final_status"] = "matched_review_required"
            spare_unknow[history_name] = _unknown_payload(history_name=history_name, history_payload=history_payload, selected=selected, reason=reason)
            review_rows.append(review_row)
            continue

        code = str(selected.get("parts_code") or "").strip()
        code_info = selected.get("_code_info") or material_codes.get(code)
        if not code:
            reason = "车型物料表已找到候选物料，但候选物料缺少编码"
            review_row["status"] = "matched_code_missing"
            review_row["reason"] = reason
            review_row["final_status"] = "code_missing"
            spare_unknow[history_name] = _unknown_payload(history_name=history_name, history_payload=history_payload, selected=selected, reason=reason)
            review_rows.append(review_row)
            continue
        if not code_info:
            reason = "车型物料表已找到候选物料，但编码未能在一料多码.xlsx 中匹配新旧编码"
            review_row["status"] = "matched_code_map_missing"
            review_row["reason"] = reason
            review_row["final_status"] = "matched_orderable_code_map_missing"
            spare_required[code] = {
                "name": selected.get("parts_name") or history_name,
                "quantity": max(_history_quantity(history_payload), 1),
                "new_code": code,
                "description": selected.get("description"),
                "code_map_missing": True,
                "review_required": True,
                "review_note": "一料多码映射缺失，已按最高相关性候选物料编码使用，需人工复核编码关系。",
                "match_evidence": {
                    "history_name": history_name,
                    "history_code": history_payload.get("code"),
                    "score": round(float(selected.get("score") or 0.0), 4),
                    "parts_sheet_code": code,
                    "match_basis": basis,
                    "code_map_missing": True,
                },
            }
            review_rows.append(review_row)
            continue
        spare_required[code] = {
            "name": selected.get("parts_name") or history_name,
            "quantity": max(_history_quantity(history_payload), 1),
            "new_code": code_info.get("new_code") or code,
            "description": code_info.get("description"),
            "match_evidence": {
                "history_name": history_name,
                "history_code": history_payload.get("code"),
                "score": round(float(selected.get("score") or 0.0), 4),
                "parts_sheet_code": code,
                "match_basis": basis,
            },
        }
        review_row["status"] = "matched_ready"
        review_row["reason"] = "车型物料表和一料多码均已匹配"
        review_row["final_status"] = "matched_orderable"
        review_rows.append(review_row)
    if spare_unknow:
        manifest.decide(f"Material matching found {len(spare_unknow)} unknown spare item(s).")
    return spare_required, spare_unknow, review_rows
