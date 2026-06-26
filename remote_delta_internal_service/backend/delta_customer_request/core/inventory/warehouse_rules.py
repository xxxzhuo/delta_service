"""Warehouse selection and pending-spare rules from statement_1.md."""

from __future__ import annotations

from typing import Any

from ..io.excel_io import safe_float
from ..schemas import ArtifactManifest


LOCATION_WAREHOUSE = {
    "深圳仓": "广东省-深圳市-坪山区",
    "大柳塔": "陕西省-榆林市-神木市",
    "宁煤仓": "宁夏省-银川市-宁东镇",
}

WAREHOUSE_ALIASES = {
    "深圳": "深圳仓",
    "深圳仓": "深圳仓",
    "大柳塔": "大柳塔",
    "大柳塔仓": "大柳塔",
    "宁煤仓": "宁煤仓",
    "宁东仓": "宁煤仓",
}


def normalize_warehouse_name(value: Any) -> str | None:
    """Normalize staged warehouse aliases to statement_1 names."""

    text = str(value or "").strip()
    if not text:
        return None
    return WAREHOUSE_ALIASES.get(text, text)


def _distance(customer_location: str, warehouse_name: str, distance_matrix: dict[str, dict[str, float]]) -> float | None:
    """Look up customer-to-warehouse distance when staged data provides it."""

    warehouse_location = LOCATION_WAREHOUSE.get(warehouse_name)
    if not warehouse_location:
        return None
    return distance_matrix.get(customer_location, {}).get(warehouse_location)


def enrich_inventory_and_pricing(
    *,
    spare_required: dict[str, dict[str, Any]],
    pricing: dict[str, dict[str, Any]],
    inventory: dict[str, dict[str, Any]],
    customer_info: dict[str, Any],
    distance_matrix: dict[str, dict[str, float]],
    manifest: ArtifactManifest,
) -> tuple[dict[str, dict[str, Any]], str, list[str]]:
    """Add pricing, warehouse information, and dispatch status to spares.

    Missing pricing, inventory, and distance rows are data-quality issues rather
    than hard processor failures. The function keeps processing but annotates
    both the artifact manifest and each affected spare so review screens can
    explain why a cost or warehouse choice may require dispatcher confirmation.
    """

    dispatch_status = "ready_to_dispatch"
    pending_reasons: list[str] = []
    customer_warehouse = normalize_warehouse_name(customer_info.get("warehouse"))
    customer_location = str(customer_info.get("location") or "")

    for code, payload in spare_required.items():
        new_code = payload.get("new_code") or code
        pricing_info = pricing.get(new_code) or pricing.get(code)
        data_quality_warnings = payload.setdefault("data_quality_warnings", [])
        if not pricing_info:
            pricing_info = {
                "new_name": payload.get("name"),
                "car_type": None,
                "subsystem": None,
                "price_missing": True,
            }
            warning = f"No pricing row found for spare `{code}`; price remains pending."
            payload["pricing_warning"] = warning
            payload["price_missing"] = True
            payload["review_required"] = True
            data_quality_warnings.append(warning)
            manifest.warn(warning)

        inventory_info = inventory.get(new_code) or inventory.get(code)
        in_stock: list[tuple[str, dict[str, Any]]] = []
        if inventory_info:
            for raw_name, state in inventory_info.get("warehouses", {}).items():
                name = normalize_warehouse_name(raw_name)
                if name and safe_float(state.get("stock")) > 0:
                    in_stock.append((name, state))
        if not in_stock:
            default_warehouse = customer_warehouse or "DefaultAvailable"
            selected = default_warehouse
            selected_state = {"stock": 999999.0, "safety_stock": 0.0, "default_available": True}
            warning = f"No usable inventory row found for spare `{code}`; defaulted stock to available."
            payload["inventory_default_available"] = True
            payload["inventory_warning"] = warning
            data_quality_warnings.append(warning)
            manifest.warn(warning)
            payload["pricing_info"] = pricing_info
            payload["warehouse_info"] = selected
            payload["warehouse_stock"] = selected_state["stock"]
            payload["warehouse_safety_stock"] = selected_state["safety_stock"]
            continue

        selected = None
        selected_state: dict[str, Any] | None = None
        if customer_warehouse and any(name == customer_warehouse for name, _ in in_stock):
            selected, selected_state = next((name, state) for name, state in in_stock if name == customer_warehouse)
        elif in_stock:
            def sort_key(item: tuple[str, dict[str, Any]]) -> float:
                distance = _distance(customer_location, item[0], distance_matrix)
                return distance if distance is not None else float("inf")

            selected, selected_state = sorted(in_stock, key=sort_key)[0]
            selected_distance = _distance(customer_location, selected, distance_matrix)
            if selected_distance is None:
                warning = f"No distance row found for customer location `{customer_location}` and warehouse `{selected}`; warehouse choice used available-stock fallback."
                payload["warehouse_distance_warning"] = warning
                data_quality_warnings.append(warning)
                manifest.warn(warning)
        else:
            selected = "ToBeOrdered"
            dispatch_status = "pending_spare"
            reason = f"Spare `{code}` had no warehouse stock and must be re-ordered; usual lead time is 15-45 days."
            pending_reasons.append(reason)
            data_quality_warnings.append(reason)

        payload["pricing_info"] = pricing_info
        payload["warehouse_info"] = selected
        payload["warehouse_stock"] = selected_state.get("stock") if selected_state else 0.0
        payload["warehouse_safety_stock"] = selected_state.get("safety_stock") if selected_state else 0.0
    return spare_required, dispatch_status, pending_reasons
