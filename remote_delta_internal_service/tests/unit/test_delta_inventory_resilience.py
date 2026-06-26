"""Unit tests for inventory/pricing fallback visibility.

Inventory enrichment is allowed to continue when staged business data is
incomplete, but every cost- or warehouse-affecting fallback must be explicit so
dispatchers can review the resulting plan with the right caution.
"""

from __future__ import annotations

from delta_customer_request.core.inventory.warehouse_rules import enrich_inventory_and_pricing
from delta_customer_request.core.observability import ArtifactManifest


def test_inventory_enrichment_records_pricing_and_distance_warnings() -> None:
    """Missing pricing and missing warehouse distance should be visible in output."""

    manifest = ArtifactManifest()
    spare_required = {
        "P-1": {"name": "测试备件", "quantity": 1},
    }

    enriched, status, pending = enrich_inventory_and_pricing(
        spare_required=spare_required,
        pricing={},
        inventory={
            "P-1": {
                "warehouses": {
                    "大柳塔": {"stock": 2, "safety_stock": 1},
                    "宁煤仓": {"stock": 3, "safety_stock": 1},
                }
            }
        },
        customer_info={"warehouse": "", "location": "未知客户位置"},
        distance_matrix={},
        manifest=manifest,
    )

    assert status == "ready_to_dispatch"
    assert pending == []
    assert enriched["P-1"]["pricing_warning"]
    assert enriched["P-1"]["warehouse_distance_warning"]
    assert enriched["P-1"]["data_quality_warnings"]
    assert any("No pricing row found" in warning for warning in manifest.warnings)
    assert any("No distance row found" in warning for warning in manifest.warnings)
