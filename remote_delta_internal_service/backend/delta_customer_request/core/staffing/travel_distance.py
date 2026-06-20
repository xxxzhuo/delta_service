"""Travel-distance helpers for senior technician dispatch."""

from __future__ import annotations

from typing import Any

from ..history.similarity import similarity_score


def infer_staff_location(
    *,
    last_task: str | None,
    customers: dict[str, dict[str, Any]],
) -> tuple[str, str | None]:
    """Infer the previous task location from a schedule task string.

    This deterministic implementation is the v2 placeholder for the NER/NLP
    step in `statement_1.md`: exact customer-name containment wins, otherwise a
    conservative fuzzy match is used.  If neither is reliable, `unknown` is
    returned and preserved for downstream diagnostics.
    """

    if not last_task:
        return "unknown", None
    task_text = str(last_task)
    for customer_name, payload in customers.items():
        if customer_name and customer_name in task_text:
            return payload.get("location") or "unknown", customer_name

    best_name = None
    best_payload = None
    best_score = 0.0
    for customer_name, payload in customers.items():
        score = similarity_score(task_text, customer_name)
        if score > best_score:
            best_score = score
            best_name = customer_name
            best_payload = payload
    if best_payload and best_score >= 0.35:
        return best_payload.get("location") or "unknown", best_name
    return "unknown", None


def lookup_distance(
    *,
    customer_location: str | None,
    staff_location: str | None,
    distance_matrix: dict[str, dict[str, float]],
) -> float | str:
    """Look up distance or preserve statement_1's `unknown` value."""

    if not customer_location or not staff_location or customer_location == "unknown" or staff_location == "unknown":
        return "unknown"
    distance = distance_matrix.get(customer_location, {}).get(staff_location)
    return distance if distance is not None else "unknown"

