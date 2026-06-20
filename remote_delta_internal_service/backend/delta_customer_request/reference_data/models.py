"""Reference-data snapshot model for service-mode request processing.

The workflow needs many lookup tables that previously came from local Excel
files under a `case_dir`.  External backend integration should provide the same
logical data as a snapshot, regardless of whether the snapshot was built from
Excel files, 简道云 API responses, a database, or a cache.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def _utc_now_iso() -> str:
    """Return an ISO timestamp suitable for snapshot metadata."""

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass(frozen=True)
class ReferenceDataSnapshot:
    """Immutable-ish bundle of all reference data required by the workflow."""

    vehicles: dict[str, dict[str, Any]]
    customers: dict[str, dict[str, Any]]
    parts_catalog: dict[str, list[dict[str, Any]]]
    material_codes: dict[str, dict[str, Any]]
    pricing: dict[str, dict[str, Any]]
    inventory: dict[str, dict[str, Any]]
    distance_matrix: dict[str, dict[str, float]]
    senior_skills: dict[str, dict[str, bool]]
    staff_schedule: dict[str, dict[str, Any]]
    history_cases: list[dict[str, Any]]
    snapshot_id: str
    source: str = "unknown"
    engineer_userids: dict[str, str] = field(default_factory=dict)
    validation_warnings: list[str] = field(default_factory=list)
    fetched_at: str = field(default_factory=_utc_now_iso)
    expires_at: str | None = None
    schema_version: str = "delta_customer_request.reference_data.v1"
    row_counts: dict[str, int] = field(default_factory=dict)

    @classmethod
    def from_sources(
        cls,
        *,
        sources: dict[str, Any],
        snapshot_id: str,
        source: str,
        fetched_at: str | None = None,
        expires_at: str | None = None,
        engineer_userids: dict[str, str] | None = None,
        validation_warnings: list[str] | None = None,
    ) -> "ReferenceDataSnapshot":
        """Build a snapshot from the existing v2 source-loader dictionary."""

        row_counts = {
            "vehicles": len(sources.get("vehicles", {})),
            "customers": len(sources.get("customers", {})),
            "parts_catalog_sheets": len(sources.get("parts_catalog", {})),
            "material_codes": len(sources.get("material_codes", {})),
            "pricing": len(sources.get("pricing", {})),
            "inventory": len(sources.get("inventory", {})),
            "distance_matrix_origins": len(sources.get("distance_matrix", {})),
            "senior_skills": len(sources.get("senior_skills", {})),
            "staff_schedule": len(sources.get("staff_schedule", {})),
            "history_cases": len(sources.get("history_cases", [])),
        }
        return cls(
            vehicles=sources["vehicles"],
            customers=sources["customers"],
            parts_catalog=sources["parts_catalog"],
            material_codes=sources["material_codes"],
            pricing=sources["pricing"],
            inventory=sources["inventory"],
            distance_matrix=sources["distance_matrix"],
            senior_skills=sources["senior_skills"],
            staff_schedule=sources["staff_schedule"],
            history_cases=sources["history_cases"],
            snapshot_id=snapshot_id,
            source=source,
            engineer_userids=engineer_userids or {},
            validation_warnings=validation_warnings or [],
            fetched_at=fetched_at or _utc_now_iso(),
            expires_at=expires_at,
            row_counts=row_counts,
        )

    def to_sources_dict(self) -> dict[str, Any]:
        """Return the dictionary shape consumed by the existing v2 stages."""

        return {
            "vehicles": self.vehicles,
            "customers": self.customers,
            "parts_catalog": self.parts_catalog,
            "material_codes": self.material_codes,
            "pricing": self.pricing,
            "inventory": self.inventory,
            "distance_matrix": self.distance_matrix,
            "senior_skills": self.senior_skills,
            "staff_schedule": self.staff_schedule,
            "history_cases": self.history_cases,
            "engineer_userids": self.engineer_userids,
        }

    def metadata(self) -> dict[str, Any]:
        """Return audit metadata without copying the full data payload."""

        return {
            "snapshot_id": self.snapshot_id,
            "source": self.source,
            "fetched_at": self.fetched_at,
            "expires_at": self.expires_at,
            "schema_version": self.schema_version,
            "row_counts": dict(self.row_counts),
            "validation_warnings": list(self.validation_warnings),
        }
