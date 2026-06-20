"""Financial calculations for Delta repair proposals."""

from __future__ import annotations

from typing import Any

from ..io.excel_io import safe_float, safe_int


def proposal_financials(
    *,
    distance: float,
    spares: dict[str, dict[str, Any]],
    travel_cost_per_km: float,
) -> tuple[float, float]:
    """Compute total cost and total profit using statement_1 formulas."""

    line_cost = 0.0
    line_revenue = 0.0
    for payload in spares.values():
        qty = safe_int(payload.get("quantity"), default=1)
        pricing = payload.get("pricing_info", {})
        line_cost += qty * (safe_float(pricing.get("unit_cost")) + safe_float(pricing.get("labor_cost")))
        line_revenue += qty * safe_float(pricing.get("total_price"))
    total_cost = round(travel_cost_per_km * distance + line_cost, 2)
    total_profit = round(line_revenue - total_cost, 2)
    return total_cost, total_profit

