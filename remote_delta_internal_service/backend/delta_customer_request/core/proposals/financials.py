"""Financial calculations for Delta repair proposals."""

from __future__ import annotations

from typing import Any

from ..io.excel_io import safe_float, safe_int


def proposal_financial_breakdown(
    *,
    distance: float,
    spares: dict[str, dict[str, Any]],
    travel_cost_per_km: float,
    distance_included_km: float = 100.0,
) -> dict[str, float]:
    """Compute quote facts for a repair proposal.

    Material/labor cost is the internal cost side. Customer quote includes
    material price, installation price, one on-site service fee, and the
    distance surcharge for the portion above the included 100 km.
    """

    line_cost = 0.0
    material_revenue = 0.0
    base_service_fee = 0.0
    extra_fee_per_km = safe_float(travel_cost_per_km)
    included_km = safe_float(distance_included_km, default=100.0)
    for payload in spares.values():
        qty = safe_int(payload.get("quantity"), default=1)
        pricing = payload.get("pricing_info", {})
        line_cost += qty * (safe_float(pricing.get("unit_cost")) + safe_float(pricing.get("labor_cost")))
        material_revenue += qty * safe_float(pricing.get("total_price"))
        base_service_fee = max(base_service_fee, safe_float(pricing.get("base_service_fee")))
        included_km = safe_float(pricing.get("distance_included_km"), default=included_km)
        extra_fee_per_km = safe_float(pricing.get("distance_extra_fee_per_km"), default=extra_fee_per_km)

    extra_distance_km = max(0.0, safe_float(distance) - included_km)
    distance_surcharge = round(extra_distance_km * extra_fee_per_km, 2)
    onsite_service_fee = round(base_service_fee, 2)
    travel_fee = round(onsite_service_fee + distance_surcharge, 2)
    total_cost = round(line_cost, 2)
    total_revenue = round(material_revenue + travel_fee, 2)
    total_profit = round(total_revenue - total_cost, 2)
    return {
        "total_cost": total_cost,
        "material_revenue": round(material_revenue, 2),
        "onsite_service_fee": onsite_service_fee,
        "distance_included_km": round(included_km, 3),
        "billable_extra_km": round(extra_distance_km, 3),
        "distance_extra_fee_per_km": round(extra_fee_per_km, 3),
        "distance_surcharge": distance_surcharge,
        "travel_fee": travel_fee,
        "total_revenue": total_revenue,
        "total_profit": total_profit,
    }


def proposal_financials(
    *,
    distance: float,
    spares: dict[str, dict[str, Any]],
    travel_cost_per_km: float,
    distance_included_km: float = 100.0,
) -> tuple[float, float]:
    """Return total material/labor cost and profit for compatibility callers."""

    breakdown = proposal_financial_breakdown(
        distance=distance,
        spares=spares,
        travel_cost_per_km=travel_cost_per_km,
        distance_included_km=distance_included_km,
    )
    return breakdown["total_cost"], breakdown["total_profit"]
