"""Runtime configuration for the Delta statement_1 v2 workflow."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class WorkflowConfig:
    """Configurable constants used across one v2 workflow run.

    Attributes:
        travel_cost_per_km: Cost constant used by the proposal financial
            formula from `statement_1.md`.
        similarity_threshold: Initial historical similarity threshold `X`.
        similarity_floor: Lowest threshold allowed before the deterministic
            search gives the agent the best available rows.
        similarity_step: Amount by which threshold `X` is lowered on each retry.
        material_match_threshold: Minimum name similarity accepted when mapping
            historical spare names to the current vehicle's parts sheet.  Keep
            this conservative so weak material-name guesses fall into manual
            review instead of becoming wrong order materials.
    """

    travel_cost_per_km: float = 1.5
    distance_included_km: float = 100.0
    similarity_threshold: float = 0.45
    similarity_floor: float = 0.15
    similarity_step: float = 0.15
    material_match_threshold: float = 0.6
    max_similar_records: int = 25
