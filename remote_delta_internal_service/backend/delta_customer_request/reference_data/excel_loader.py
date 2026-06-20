"""Excel-backed reference-data provider compatible with the current v2 inputs."""

from __future__ import annotations

from pathlib import Path

from delta_customer_request.core.sources import (
    load_customer_master,
    load_distance_matrix,
    load_history_cases,
    load_inventory_catalog,
    load_material_code_map,
    load_parts_catalog,
    load_pricing_catalog,
    load_senior_skill_matrix,
    load_staff_schedule,
    load_vehicle_master,
)

from .models import ReferenceDataSnapshot


class ExcelReferenceDataProvider:
    """Load a `ReferenceDataSnapshot` from an Excel input directory.

    This provider is the migration bridge from the case-runner world to the
    service world.  It keeps the existing Excel parsing behavior, but exposes
    the result as a snapshot so the request processor does not know where the
    data came from.
    """

    def __init__(self, data_dir: Path, *, snapshot_id: str | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.snapshot_id = snapshot_id

    def current_snapshot(self) -> ReferenceDataSnapshot:
        """Load and return the current Excel-backed snapshot."""

        sources = {
            "vehicles": load_vehicle_master(self.data_dir),
            "customers": load_customer_master(self.data_dir),
            "parts_catalog": load_parts_catalog(self.data_dir),
            "material_codes": load_material_code_map(self.data_dir),
            "pricing": load_pricing_catalog(self.data_dir),
            "inventory": load_inventory_catalog(self.data_dir),
            "distance_matrix": load_distance_matrix(self.data_dir),
            "senior_skills": load_senior_skill_matrix(self.data_dir),
            "staff_schedule": load_staff_schedule(self.data_dir),
            "history_cases": load_history_cases(self.data_dir),
        }
        snapshot_id = self.snapshot_id or f"excel:{self.data_dir}"
        return ReferenceDataSnapshot.from_sources(sources=sources, snapshot_id=snapshot_id, source="excel")
