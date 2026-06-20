"""Build dispatcher-facing Delta repair proposals.

The proposal stage always returns three business choices for dispatcher review:
fastest response, lowest cost, and best value. When source data only contains one
usable technician, the same assignment may appear under more than one strategy,
but the labels stay stable so the review workflow is predictable.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..config import WorkflowConfig
from ..io.excel_io import parse_iso_date, safe_float
from .financials import proposal_financials


FASTEST_PROPOSAL_KEY = "fatest_response"
VALUE_PROPOSAL_KEY = "best_value"


def _next_day(value: str) -> str:
    """Return the nearest deterministic dispatch date for v2 non-senior work."""

    return (parse_iso_date(value) + timedelta(days=1)).isoformat()


def _numeric_distance(value: Any) -> float:
    """Convert candidate distance to float, treating unknown as very far."""

    if value == "unknown":
        return float("inf")
    return safe_float(value, default=float("inf"))


def _customer_maintenance_distance(customer_info: dict[str, Any]) -> tuple[float, str | None]:
    """Return customer maintenance distance plus a warning when data is absent."""

    raw = customer_info.get("distance_for_maintanence")
    if raw in {None, ""}:
        return 0.0, "Customer maintenance distance was missing; proposal travel cost used 0 km fallback."
    distance = safe_float(raw)
    return distance, None


def _preferred_staff_for_customer(analysis: dict[str, Any], customer_info: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """Return the best staff assignment for both regular and senior tasks."""

    candidates = analysis.get("senior_maintenance_candidates", {})
    original_assignee = str(customer_info.get("senior_maintenance") or "").strip()
    if original_assignee:
        return original_assignee, candidates.get(original_assignee) or {}
    history_members = analysis.get("maintenance_member_history") or []
    for member in history_members:
        name = str(member or "").strip()
        if name:
            return name, candidates.get(name) or {}
    viable = [
        (name, payload)
        for name, payload in candidates.items()
        if isinstance(payload, dict) and payload.get("available_date")
    ]
    if viable:
        name, payload = min(viable, key=lambda item: (item[1].get("available_date") or "", _numeric_distance(item[1].get("distance")), item[0]))
        return name, payload
    return None, {}


def _response_days(request_date: str, scheduled_date: str | None) -> int:
    """Return response days from request date, using a large value for missing dates."""

    if not scheduled_date:
        return 9999
    return max(0, (parse_iso_date(scheduled_date) - parse_iso_date(request_date)).days)


def _candidate_rows(analysis: dict[str, Any], customer_info: dict[str, Any]) -> list[tuple[str | None, dict[str, Any]]]:
    """Return all usable staff candidate rows, falling back to preferred staff."""

    candidates = analysis.get("senior_maintenance_candidates", {})
    rows = [
        (name, payload)
        for name, payload in candidates.items()
        if isinstance(payload, dict) and payload.get("available_date")
    ]
    if rows:
        return rows
    staff_name, staff_payload = _preferred_staff_for_customer(analysis, customer_info)
    return [(staff_name, staff_payload or {})]


def _normalized(value: float, values: list[float]) -> float:
    """Normalize a numeric value into 0..1 for ranking."""

    finite_values = [item for item in values if item != float("inf")]
    if not finite_values:
        return 1.0
    low = min(finite_values)
    high = max(finite_values)
    if high == low:
        return 0.0
    if value == float("inf"):
        return 1.0
    return (value - low) / (high - low)


def build_proposals(
    *,
    request_date: str,
    customer_info: dict[str, Any],
    analysis: dict[str, Any],
    config: WorkflowConfig,
) -> dict[str, dict[str, Any]]:
    """Build the three dispatcher candidate proposals after dispatch is ready."""

    spares = analysis.get("spare_required", {})
    candidates = _candidate_rows(analysis, customer_info)

    def render(name: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        scheduled_date = payload.get("available_date") or _next_day(request_date)
        distance = _numeric_distance(payload.get("distance"))
        distance_warning = None
        if distance == float("inf"):
            distance, customer_distance_warning = _customer_maintenance_distance(customer_info)
            distance_warning = (
                f"Candidate `{name or 'unassigned'}` distance was unknown; "
                f"used customer maintenance distance fallback."
            )
            if customer_distance_warning:
                distance_warning = f"{distance_warning} {customer_distance_warning}"
        total_cost, total_profit = proposal_financials(
            distance=distance,
            spares=spares,
            travel_cost_per_km=config.travel_cost_per_km,
        )
        rendered = {
            "station": payload.get("station") or customer_info.get("warehouse") or "待确认工作站",
            "scheduled_date": scheduled_date,
            "staff": name,
            "distance": round(distance, 3),
            "total_cost": total_cost,
            "total_profit": total_profit,
            "response_days": _response_days(request_date, scheduled_date),
        }
        if distance_warning:
            rendered["distance_warning"] = distance_warning
        return rendered

    rendered_candidates = [(name, payload, render(name, payload)) for name, payload in candidates]
    fastest = min(
        rendered_candidates,
        key=lambda item: (item[2].get("response_days", 9999), item[2].get("scheduled_date") or "", item[2].get("distance", float("inf")), str(item[0] or "")),
    )
    cheapest = min(
        rendered_candidates,
        key=lambda item: (item[2].get("total_cost", float("inf")), item[2].get("response_days", 9999), str(item[0] or "")),
    )

    costs = [safe_float(item[2].get("total_cost"), default=float("inf")) for item in rendered_candidates]
    response_days = [safe_float(item[2].get("response_days"), default=float("inf")) for item in rendered_candidates]
    already_selected = {str(fastest[0] or "").strip(), str(cheapest[0] or "").strip()}

    def value_rank(item: tuple[str | None, dict[str, Any], dict[str, Any]]) -> tuple[float, int, float, str]:
        proposal = item[2]
        cost_score = _normalized(safe_float(proposal.get("total_cost"), default=float("inf")), costs)
        time_score = _normalized(safe_float(proposal.get("response_days"), default=float("inf")), response_days)
        duplicate_penalty = 1 if str(item[0] or "").strip() in already_selected and len(rendered_candidates) > 1 else 0
        return (cost_score * 0.55 + time_score * 0.45 + duplicate_penalty, duplicate_penalty, cost_score, str(item[0] or ""))

    best_value = min(rendered_candidates, key=value_rank)
    best_value[2]["value_score"] = round(value_rank(best_value)[0], 4)
    return {
        FASTEST_PROPOSAL_KEY: fastest[2],
        "cost_optimized": cheapest[2],
        VALUE_PROPOSAL_KEY: best_value[2],
    }


def select_proposal_name(emergency_grade: int, importance_grade: int) -> str:
    """Apply statement_1's proposal selection rule."""

    if emergency_grade > 8 or emergency_grade + importance_grade > 15:
        return FASTEST_PROPOSAL_KEY
    return "cost_optimized"
