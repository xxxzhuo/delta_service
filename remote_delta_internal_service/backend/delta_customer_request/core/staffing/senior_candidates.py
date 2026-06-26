"""Senior technician candidate generation."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.core.timezone import beijing_today

from .travel_distance import infer_staff_location, lookup_distance


def build_senior_candidates(
    *,
    issue_type: str,
    customer_info: dict[str, Any],
    senior_skills: dict[str, dict[str, bool]],
    staff_schedule: dict[str, dict[str, Any]],
    customers: dict[str, dict[str, Any]],
    distance_matrix: dict[str, dict[str, float]],
) -> dict[str, dict[str, Any]]:
    """Build the statement-shaped senior candidate map."""

    candidates: dict[str, dict[str, Any]] = {}
    preferred_name = str(customer_info.get("senior_maintenance") or "").strip()
    customer_name = str(customer_info.get("customer_name") or "").strip()
    default_available_date = (beijing_today() + timedelta(days=1)).isoformat()
    if preferred_name and senior_skills.get(preferred_name, {}).get(issue_type):
        schedule = staff_schedule.get(preferred_name, {})
        candidates[preferred_name] = {
            "available_date": schedule.get("available_date") or default_available_date,
            "last_task": schedule.get("last_task"),
            "location_staff": customer_info.get("location") or customer_name or customer_info.get("warehouse") or "unknown",
            "matched_previous_customer": customer_name or None,
            "station": customer_info.get("warehouse") or customer_info.get("location") or customer_name,
            "distance": 0.0,
            "distance_source": "mine_responsibility_mapping",
            "priority": "mine_responsible_engineer",
        }

    for name, skills in senior_skills.items():
        if name in candidates:
            continue
        if not skills.get(issue_type):
            continue
        schedule = staff_schedule.get(name, {})
        staff_location, matched_customer = infer_staff_location(last_task=schedule.get("last_task"), customers=customers)
        distance = lookup_distance(
            customer_location=customer_info.get("location"),
            staff_location=staff_location,
            distance_matrix=distance_matrix,
        )
        if distance == "unknown":
            distance = 999.0
        candidates[name] = {
            "available_date": schedule.get("available_date") or default_available_date,
            "last_task": schedule.get("last_task"),
            "location_staff": staff_location,
            "matched_previous_customer": matched_customer,
            "station": staff_location if staff_location != "unknown" else customer_info.get("warehouse"),
            "distance": distance,
            "distance_source": "fallback_non_responsible_engineer",
        }
    return candidates
