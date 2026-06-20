"""Build `collected_info.json` payloads."""

from __future__ import annotations

from typing import Any

from ..schemas import RequestPayload, request_to_dict


def build_collected_info(
    *,
    request: RequestPayload,
    car_info: dict[str, Any],
    customer_info: dict[str, Any],
    analysis: dict[str, Any],
) -> dict[str, Any]:
    """Return the statement-shaped collected-info payload."""

    return {
        "request_info": request_to_dict(request),
        "car_info": car_info,
        "customer_info": {
            "umbrella_group": customer_info.get("umbrella_group"),
            "company_name": customer_info.get("company_name"),
            "customer_name": customer_info.get("customer_name"),
            "province": customer_info.get("province"),
            "city": customer_info.get("city"),
            "county": customer_info.get("county"),
            "warehouse": customer_info.get("warehouse"),
            "distance_for_maintanence": customer_info.get("distance_for_maintanence"),
            "senior_maintenance": customer_info.get("senior_maintenance"),
            "junior_maintenance": customer_info.get("junior_maintenance"),
            "number_of_cars": customer_info.get("number_of_cars"),
        },
        "analysis": analysis,
    }

