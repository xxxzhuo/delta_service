"""Evidence-portfolio reasoning helpers for Delta history retrieval.

The original history filter treated direction differences such as left/right as
hard conflicts.  That is too strict for repair reasoning: a left lower-arm case
can still teach the repair pattern for a right lower-arm request, although its
material code must not be copied.  This module keeps that distinction explicit
by classifying cases by evidence purpose and transfer scope.

Exact historical replays get a separate direct-evidence path. If the current
request text matches a same-vehicle historical row, sparse domain vocabulary
must not demote that row and accidentally hide its material evidence.
"""

from __future__ import annotations

import re
from typing import Any

from .similarity import extract_fault_text


OPPOSITE_DIRECTIONS = {"左": "右", "右": "左", "上": "下", "下": "上", "前": "后", "后": "前"}
ORIENTATION_TOKENS = tuple(OPPOSITE_DIRECTIONS)
COMPONENT_TERMS = (
    "CAN线",
    "CAN",
    "通讯线",
    "线缆",
    "线束",
    "下摆臂",
    "上摆臂",
    "摆臂",
    "球头",
    "减震器",
    "减振器",
    "雨刮连动杆",
    "连动杆",
    "雨刮",
    "雨刷",
    "倒车喇叭",
    "喇叭",
    "油封",
    "密封圈",
    "制动器",
    "制动",
    "刹车",
    "转向",
    "电机",
    "电池",
    "灯",
    "轮胎",
    "玻璃",
    "升降器",
    "门锁",
    "门拉手",
    "门把手",
    "半轴",
    "传动轴",
    "钢板弹簧",
    "后钢板",
    "钢板",
    "板簧",
    "U型螺栓",
    "U型螺母",
    "螺栓",
    "螺母",
)
SYMPTOM_TERMS = (
    "磨损",
    "报废",
    "更换",
    "漏油",
    "渗油",
    "异响",
    "断裂",
    "损坏",
    "坏",
    "失效",
    "报警",
    "无法启动",
    "不通电",
    "不会行走",
)
GENERIC_SYMPTOMS = {"漏油", "渗油", "异响", "损坏", "坏", "磨损"}


def _contains_terms(text: str, terms: tuple[str, ...]) -> set[str]:
    """Return the known domain terms found in one text fragment."""

    return {term for term in terms if term in text}


def _orientation_tokens(text: str) -> set[str]:
    """Return direction words that constrain where a fault or material applies."""

    return {token for token in ORIENTATION_TOKENS if token in text}


def _split_fault_fragments(text: str) -> list[str]:
    """Split a free-form fault description into local fault fragments."""

    fault_text = extract_fault_text(text)
    fragments = [fragment.strip() for fragment in re.split(r"[，,；;、\n]+|(?:和|及|以及)", fault_text) if fragment.strip()]
    return fragments or ([fault_text.strip()] if fault_text.strip() else [])


def extract_fault_atoms(description: Any) -> list[dict[str, Any]]:
    """Extract small, auditable fault atoms from one repair request.

    The extraction is intentionally conservative and deterministic.  It gives
    LLM prompts and trace payloads a stable coordinate system, but it does not
    decide final similarity by itself.
    """

    atoms: list[dict[str, Any]] = []
    for index, fragment in enumerate(_split_fault_fragments(str(description or "")), start=1):
        components = sorted(_contains_terms(fragment, COMPONENT_TERMS), key=len, reverse=True)
        symptoms = sorted(_contains_terms(fragment, SYMPTOM_TERMS), key=len, reverse=True)
        orientations = "".join(token for token in ORIENTATION_TOKENS if token in fragment)
        atoms.append(
            {
                "atom_id": f"A{index}",
                "component": components[0] if components else "",
                "component_terms": components,
                "orientation": orientations,
                "symptom": symptoms[0] if symptoms else "",
                "symptom_terms": symptoms,
                "raw_text": fragment,
            }
        )
    return atoms


def _case_text(item: dict[str, Any]) -> str:
    """Build a case text containing problem, plan, and material names."""

    spare_names = " ".join(str(name) for name in (item.get("spares") or {}))
    return " ".join(str(value or "") for value in (item.get("description"), item.get("repair_plan"), spare_names))


def _normalized_fault_text(value: Any) -> str:
    """Return a punctuation-insensitive fault string for exact replay checks."""

    text = extract_fault_text(str(value or "")).upper()
    return re.sub(r"[\s，,。.;；:：、（）()【】\[\]{}《》<>!！?？\-—_]+", "", text)


def _is_exact_replay(*, request_description: str, item: dict[str, Any], score: float, same_entity: bool, same_type: bool) -> bool:
    """Return whether a row should be trusted as a direct replay precedent.

    Component extraction is conservative and will miss some sparse part names.
    A same-vehicle exact-text replay is stronger evidence than those lexical
    gaps. The high-score same-entity branch protects replay captures whose
    frontend request text wraps the same core historical description.
    """

    request_text = _normalized_fault_text(request_description)
    case_text = _normalized_fault_text(item.get("description") or "")
    if request_text and case_text and request_text == case_text:
        return True
    if same_entity and score >= 0.98:
        return True
    return bool(same_type and request_text and case_text and request_text in case_text and score >= 0.98)


def _has_opposite_orientation(left: set[str], right: set[str]) -> bool:
    """Return whether two orientation token sets contain mirrored positions."""

    # A request that explicitly says "左右" or "前后" is bilateral, not a
    # direction conflict. Treating it as mirrored would demote exact self
    # replays such as "下摆臂左右都坏了" and drop their material evidence.
    bilateral = {token for token in left if OPPOSITE_DIRECTIONS[token] in left}
    comparable_left = left - bilateral
    return any(OPPOSITE_DIRECTIONS[token] in right for token in comparable_left)


def _best_atom_relation(atoms: list[dict[str, Any]], case_text: str) -> tuple[list[str], set[str], set[str], bool]:
    """Return matched atom ids and shared case terms for portfolio labeling."""

    case_components = _contains_terms(case_text, COMPONENT_TERMS)
    case_symptoms = _contains_terms(case_text, SYMPTOM_TERMS)
    case_orientation = _orientation_tokens(case_text)
    matched_atom_ids: list[str] = []
    request_orientation: set[str] = set()
    for atom in atoms:
        atom_components = set(atom.get("component_terms") or [])
        atom_symptoms = set(atom.get("symptom_terms") or [])
        atom_orientation = _orientation_tokens(atom.get("orientation") or atom.get("raw_text") or "")
        component_overlap = bool(atom_components & case_components)
        symptom_overlap = bool(atom_symptoms & case_symptoms)
        if component_overlap or symptom_overlap:
            matched_atom_ids.append(str(atom.get("atom_id") or ""))
            request_orientation |= atom_orientation
    mirrored = _has_opposite_orientation(request_orientation, case_orientation)
    return matched_atom_ids, case_components, case_symptoms, mirrored


def _transferability(evidence_type: str, relation_type: str, *, same_entity: bool, same_type: bool) -> dict[str, Any]:
    """Describe which parts of a historical case may transfer downstream."""

    if evidence_type == "direct_evidence":
        material_names: str | bool = "exact"
        reason = "故障部位和表现直接匹配；物料名可作为历史证据，但编码仍需当前车型物料表和一料多码确认。"
    elif evidence_type == "analogical_evidence":
        material_names = "category_only"
        reason = "历史案例与当前请求属于可类比维修结构；维修经验可参考，但方向/车型敏感物料编码不可直接迁移。"
    elif evidence_type == "contextual_evidence":
        material_names = "no"
        reason = "案例只提供车型、车架或矿区背景，不足以贡献物料或确定维修方案。"
    else:
        material_names = "no"
        reason = "案例不适合作为确定证据，只能用于风险提示或排除说明。"

    return {
        "can_transfer_issue_type": evidence_type in {"direct_evidence", "analogical_evidence"} or same_type,
        "can_transfer_repair_plan": evidence_type in {"direct_evidence", "analogical_evidence"},
        "can_transfer_staffing": evidence_type in {"direct_evidence", "analogical_evidence", "contextual_evidence"},
        "can_transfer_severity": evidence_type in {"direct_evidence", "analogical_evidence", "contextual_evidence"} or same_entity,
        "can_transfer_material_names": material_names,
        "can_transfer_material_codes": False,
        "reason": reason,
    }


def classify_history_case(
    *,
    request_description: str,
    fault_atoms: list[dict[str, Any]],
    item: dict[str, Any],
) -> dict[str, Any]:
    """Classify one ranked history row by evidence purpose and transfer limits."""

    text = _case_text(item)
    matched_atom_ids, case_components, case_symptoms, mirrored = _best_atom_relation(fault_atoms, text)
    score = float(item.get("similarity") or 0.0)
    same_entity = bool(item.get("same_entity"))
    same_type = bool(item.get("same_type"))
    request_components = {term for atom in fault_atoms for term in (atom.get("component_terms") or [])}
    request_symptoms = {term for atom in fault_atoms for term in (atom.get("symptom_terms") or [])}
    component_overlap = bool(request_components & case_components)
    symptom_overlap = bool(request_symptoms & case_symptoms)

    if _is_exact_replay(request_description=request_description, item=item, score=score, same_entity=same_entity, same_type=same_type):
        evidence_type = "direct_evidence"
        relation_type = "exact_history_replay"
        matched_atom_ids = matched_atom_ids or [str(atom.get("atom_id") or "") for atom in fault_atoms if atom.get("atom_id")]
        mirrored = False
    elif component_overlap and (symptom_overlap or score >= 0.85) and not mirrored:
        evidence_type = "direct_evidence"
        relation_type = "same_component_same_orientation"
    elif component_overlap and mirrored:
        evidence_type = "analogical_evidence"
        relation_type = "mirrored_component"
    elif component_overlap:
        evidence_type = "analogical_evidence"
        relation_type = "same_component_different_orientation"
    elif symptom_overlap and case_symptoms & GENERIC_SYMPTOMS:
        evidence_type = "cautionary_evidence"
        relation_type = "same_symptom_different_component"
    elif same_entity or same_type:
        evidence_type = "contextual_evidence"
        relation_type = "same_vehicle_or_type_context"
    else:
        evidence_type = "non_applicable"
        relation_type = "generic_overlap" if symptom_overlap else "unrelated"

    risk_flags: list[str] = []
    if mirrored:
        risk_flags.extend(["orientation_differs", "material_code_not_transferable"])
    if evidence_type == "cautionary_evidence":
        risk_flags.append("generic_symptom_only")
    if evidence_type == "non_applicable":
        risk_flags.append("not_usable_as_evidence")

    transferability = _transferability(evidence_type, relation_type, same_entity=same_entity, same_type=same_type)
    return {
        "case_id": str(item.get("request_id") or ""),
        "matched_atom_ids": [atom_id for atom_id in matched_atom_ids if atom_id],
        "evidence_type": evidence_type,
        "relation_type": relation_type,
        "transferability": transferability,
        "confidence": score,
        "evidence_notes": [
            f"relation={relation_type}",
            f"components={','.join(sorted(case_components)) or 'none'}",
            f"symptoms={','.join(sorted(case_symptoms)) or 'none'}",
        ],
        "risk_flags": risk_flags,
    }


def attach_case_portfolio(
    ranked_cases: list[dict[str, Any]],
    *,
    request_description: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ranked cases enriched with portfolio metadata.

    Returns:
        A tuple of ``(fault_atoms, case_portfolio, enriched_cases)``.  The
        enriched cases keep the original history row fields and add
        ``evidence_type``, ``relation_type``, and ``transferability`` so older
        stages can continue to receive dict rows while becoming transfer-aware.
    """

    fault_atoms = extract_fault_atoms(request_description)
    portfolio: list[dict[str, Any]] = []
    enriched: list[dict[str, Any]] = []
    for item in ranked_cases:
        portfolio_item = classify_history_case(
            request_description=request_description,
            fault_atoms=fault_atoms,
            item=item,
        )
        portfolio.append(portfolio_item)
        enriched_item = dict(item)
        enriched_item.update(
            {
                "matched_atom_ids": portfolio_item["matched_atom_ids"],
                "evidence_type": portfolio_item["evidence_type"],
                "relation_type": portfolio_item["relation_type"],
                "transferability": portfolio_item["transferability"],
                "evidence_risk_flags": portfolio_item["risk_flags"],
            }
        )
        enriched.append(enriched_item)
    return fault_atoms, portfolio, enriched
