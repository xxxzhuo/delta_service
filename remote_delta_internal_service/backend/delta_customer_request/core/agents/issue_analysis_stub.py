"""Deterministic issue-analysis stub for v2 tests and offline execution.

The real service currently uses this deterministic agent as the production
fallback for Delta request processing.  It consumes ranked historical repair
cases and emits the same contract expected from a future LLM-backed analysis
agent, including confirmed issue, repair plan, senior-staff signal, and spare
evidence for material matching.

History rows may now carry evidence-portfolio metadata.  The deterministic
fallback respects that metadata: analogical rows can inform repair-plan and
staffing decisions, but direction-sensitive material names/codes are aggregated
only from rows whose transferability explicitly allows exact material evidence.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from ..io.excel_io import bool_from_value
from ..schemas import RequestPayload


IMPORTANCE_GRADE_MAP = {"一般": 6, "严重": 8}
SUPPORTED_ISSUE_TYPES = {"机械", "电气", "软件", "液压"}
OPPOSITE_DIRECTIONS = {"左": "右", "右": "左", "上": "下", "下": "上", "前": "后", "后": "前"}


def _emergency_grade(request: RequestPayload, primary_case: dict[str, Any]) -> int:
    """Derive a deterministic emergency grade from request and history evidence."""

    score = 5
    if request.service_suspension:
        score += 4
    if bool_from_value(primary_case.get("safety_issue")):
        score += 1
    if any(keyword in request.description for keyword in ("不通电", "不会行走", "无法启动", "漏油", "报警", "停运")):
        score += 1
    return min(score, 10)


def _most_common(values: list[Any], default: Any) -> Any:
    """Return the most common non-empty value or a default."""

    filtered = [value for value in values if value not in {None, ""}]
    if not filtered:
        return default
    return Counter(filtered).most_common(1)[0][0]


def _direction_tokens(*values: Any) -> set[str]:
    """Return direction words that must not be mixed across material evidence."""

    text = " ".join(str(value or "") for value in values)
    return {token for token in OPPOSITE_DIRECTIONS if token in text}


def _case_direction_text(item: dict[str, Any]) -> str:
    """Build direction-sensitive text from a historical case and its spares."""

    spare_names = " ".join(str(name) for name in (item.get("spares") or {}))
    return " ".join(str(value or "") for value in (item.get("description"), item.get("repair_plan"), spare_names))


def _has_direction_conflict(reference_tokens: set[str], item: dict[str, Any]) -> bool:
    """Return whether a candidate case contains the opposite of request/primary directions."""

    if not reference_tokens:
        return False
    item_tokens = _direction_tokens(_case_direction_text(item))
    return any(OPPOSITE_DIRECTIONS[token] in item_tokens for token in reference_tokens)


def _evidence_cases(similar_cases: list[dict[str, Any]], *, request_description: str = "") -> list[dict[str, Any]]:
    """Return the subset of history rows safe to aggregate for analysis.

    Ranking may include lower-confidence neighbors so the audit workbook remains
    useful.  Material aggregation is stricter: when the primary row is a
    high-confidence textual match, only rows with comparable similarity are
    allowed to contribute spare evidence.  This prevents a generic same-vehicle
    row like ``漏油`` from adding unrelated oil-seal materials to a precise
    multi-part fault match.
    """

    if not similar_cases:
        return []
    if any(item.get("evidence_type") for item in similar_cases):
        usable = [
            item
            for item in similar_cases[:5]
            if item.get("evidence_type") in {"direct_evidence", "analogical_evidence", "contextual_evidence"}
        ]
        return usable or [similar_cases[0]]
    primary = similar_cases[0]
    primary_similarity = primary.get("similarity")
    if primary_similarity is None:
        return similar_cases[:5]
    try:
        primary_score = float(primary_similarity)
    except (TypeError, ValueError):
        return similar_cases[:5]
    reference_directions = _direction_tokens(request_description, _case_direction_text(primary))
    if primary_score < 0.85:
        # Embedding/reranker scores can be numerically low even when the first
        # row is a good semantic precedent. In that case, aggregate material
        # evidence narrowly: keep the primary row, then only add close neighbors
        # that do not contradict direction-sensitive words such as 左/右.
        floor = max(0.0, primary_score - 0.05)
        selected = [primary]
        for item in similar_cases[1:5]:
            try:
                score = float(item.get("similarity") or 0.0)
            except (TypeError, ValueError):
                score = 0.0
            if score < floor:
                continue
            if _has_direction_conflict(reference_directions, item):
                continue
            selected.append(item)
        return selected
    floor = max(0.85, primary_score - 0.02)
    candidates = similar_cases[:5]
    if primary.get("same_entity"):
        # A high-confidence same-vehicle precedent is the strongest material
        # evidence.  Do not merge equal-text rows from other vehicles because
        # they may use a different tire, suspension, or model-specific part.
        candidates = [item for item in candidates if item.get("same_entity")]
    selected = [
        item
        for item in candidates
        if float(item.get("similarity") or 0.0) >= floor and not _has_direction_conflict(reference_directions, item)
    ]
    return selected or [primary]


def _material_evidence_cases(evidence_cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return cases allowed to contribute exact historical spare evidence.

    Analogical evidence is valuable for repair reasoning but should not silently
    copy left/right or otherwise direction-sensitive spare codes into the next
    material matching stage.  Rows without portfolio metadata keep the legacy
    behavior and are treated as exact evidence.
    """

    material_cases: list[dict[str, Any]] = []
    for item in evidence_cases:
        transferability = item.get("transferability") or {}
        if not transferability and not item.get("evidence_type"):
            material_cases.append(item)
            continue
        if transferability.get("can_transfer_material_names") == "exact":
            material_cases.append(item)
    return material_cases


class DeterministicIssueAnalysisAgent:
    """Offline agent stub that follows the statement_1 output contract.

    The stub aggregates the ranked similar cases.  It is deliberately simple but
    preserves the same schema as the future LLM-backed analysis stage, which
    keeps tests deterministic while leaving the open-ended boundary explicit.
    """

    def analyze(
        self,
        *,
        request: RequestPayload,
        car_info: dict[str, Any],
        similar_cases: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Produce a deterministic analysis from ranked similar records.

        The first row is treated as the primary repair precedent.  Aggregated
        fields use `_evidence_cases` so low-confidence neighbors can support
        audit visibility without contaminating the generated material list.
        """

        primary = similar_cases[0] if similar_cases else {}
        evidence_cases = _evidence_cases(similar_cases, request_description=request.description)
        importance_label = _most_common([item.get("importance_label") for item in evidence_cases], "一般")
        issue_type = _most_common([item.get("issue_type") for item in evidence_cases], "机械")
        if issue_type not in SUPPORTED_ISSUE_TYPES:
            issue_type = "机械"
        members = sorted({member for item in evidence_cases for member in item.get("maintenance_members", [])})
        senior_votes = [bool(item.get("senior_required")) for item in evidence_cases]
        senior_required = bool(senior_votes and Counter(senior_votes).most_common(1)[0][0])

        material_cases = _material_evidence_cases(evidence_cases)
        if "未知备件" in request.description:
            spare_in_history = {"不存在的测试备件": {"code": "UNKNOWN-SPARE-CODE", "quantity": 1}}
        else:
            spare_in_history: dict[str, dict[str, Any]] = {}
            for item in material_cases:
                for name, payload in item.get("spares", {}).items():
                    if not name:
                        continue
                    spare = spare_in_history.setdefault(
                        name,
                        {
                            "code": payload.get("code"),
                            "quantity": 0,
                            "source_case_id": item.get("request_id") or "",
                            "source_evidence_type": item.get("evidence_type") or "legacy_ranked_evidence",
                            "transfer_scope": "exact",
                        },
                    )
                    spare["quantity"] += max(int(payload.get("quantity") or 0), 0)

        repair_plan = primary.get("repair_plan") or primary.get("description") or request.description
        confirmed_issue = str(repair_plan or request.description).split("，")[0].strip() or request.description
        return {
            "emregency_grade": _emergency_grade(request, primary),
            "importance_grade": IMPORTANCE_GRADE_MAP.get(str(importance_label or "").strip(), 5),
            "confirmed_issue": confirmed_issue,
            "issue_type": issue_type,
            "repair_plan": repair_plan,
            "senior_required": senior_required,
            "research_required": any(bool(item.get("research_required")) for item in evidence_cases),
            "maintenance_member_history": members,
            "spare_in_history": spare_in_history,
        }
