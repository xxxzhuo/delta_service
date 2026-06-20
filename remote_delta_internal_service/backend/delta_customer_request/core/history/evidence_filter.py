"""Shared historical-evidence filtering for deterministic and LLM stages.

History retrieval is useful for both direct aggregation and LLM prompts, but a
retrieved row can be useful in different ways.  A mirrored left/right suspension
case, for example, may transfer repair experience while its material code is
not safe to copy.  This module therefore keeps the legacy support/weak/conflict
buckets for compatibility while also producing a richer evidence portfolio that
describes relation type and transfer scope.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .reasoning import attach_case_portfolio


OPPOSITE_DIRECTIONS = {"左": "右", "右": "左", "上": "下", "下": "上", "前": "后", "后": "前"}


@dataclass(frozen=True)
class HistoryEvidenceBuckets:
    """Bucketed retrieval output shared by open-stage implementations.

    `supporting_cases`, `weak_cases`, and `conflicting_cases` preserve the
    pre-existing public shape.  `fault_atoms` and `case_portfolio` are the new
    audit contract: downstream stages use them to understand whether a case is
    direct evidence, analogical evidence, contextual evidence, or merely a
    cautionary/non-applicable neighbor.
    """

    supporting_cases: list[dict[str, Any]] = field(default_factory=list)
    weak_cases: list[dict[str, Any]] = field(default_factory=list)
    conflicting_cases: list[dict[str, Any]] = field(default_factory=list)
    fault_atoms: list[dict[str, Any]] = field(default_factory=list)
    case_portfolio: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, list[dict[str, Any]]]:
        """Return a JSON-serializable bucket payload."""

        return {
            "supporting_cases": self.supporting_cases,
            "weak_cases": self.weak_cases,
            "conflicting_cases": self.conflicting_cases,
            "fault_atoms": self.fault_atoms,
            "case_portfolio": self.case_portfolio,
        }


def direction_tokens(*values: Any) -> set[str]:
    """Return direction words that materially change vehicle-part meaning."""

    text = " ".join(str(value or "") for value in values)
    return {token for token in OPPOSITE_DIRECTIONS if token in text}


def case_direction_text(item: dict[str, Any]) -> str:
    """Build direction-sensitive text from a historical row and its materials."""

    spare_names = " ".join(str(name) for name in (item.get("spares") or {}))
    return " ".join(str(value or "") for value in (item.get("description"), item.get("repair_plan"), spare_names))


def has_direction_conflict(reference_tokens: set[str], item: dict[str, Any]) -> bool:
    """Return whether a case mentions the opposite of request/primary directions."""

    if not reference_tokens:
        return False
    item_tokens = direction_tokens(case_direction_text(item))
    return any(OPPOSITE_DIRECTIONS[token] in item_tokens for token in reference_tokens)


def bucket_history_evidence(
    ranked_cases: list[dict[str, Any]],
    *,
    request_description: str,
    weak_case_delta: float = 0.06,
    top_k_context: int = 5,
    allow_conflict_cases_in_context: bool = False,
) -> HistoryEvidenceBuckets:
    """Split ranked history into supporting, weak, and non-applicable evidence.

    The primary row is always supporting because downstream deterministic logic
    and dispatcher views need one leading precedent when retrieval found
    anything. Other rows stay close to the primary score and may be supporting
    when their portfolio label is direct or analogical evidence.  Direction
    differences no longer create hard conflicts by themselves; they become
    transferability constraints in `case_portfolio`.
    """

    if not ranked_cases:
        return HistoryEvidenceBuckets()

    fault_atoms, case_portfolio, enriched_cases = attach_case_portfolio(
        ranked_cases[:top_k_context],
        request_description=request_description,
    )
    primary = enriched_cases[0]
    try:
        primary_score = float(primary.get("similarity") or 0.0)
    except (TypeError, ValueError):
        primary_score = 0.0

    supporting = [primary]
    weak: list[dict[str, Any]] = []
    conflicting: list[dict[str, Any]] = []
    support_floor = max(0.0, primary_score - weak_case_delta)

    for item in enriched_cases[1:top_k_context]:
        try:
            score = float(item.get("similarity") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        evidence_type = item.get("evidence_type") or "contextual_evidence"
        if evidence_type == "non_applicable":
            conflicting.append(item)
            if allow_conflict_cases_in_context:
                supporting.append(item)
            continue
        if score >= support_floor and evidence_type in {"direct_evidence", "analogical_evidence"} and (item.get("same_entity") or not primary.get("same_entity")):
            supporting.append(item)
        else:
            weak.append(item)

    return HistoryEvidenceBuckets(
        supporting_cases=supporting,
        weak_cases=weak,
        conflicting_cases=conflicting,
        fault_atoms=fault_atoms,
        case_portfolio=case_portfolio,
    )
