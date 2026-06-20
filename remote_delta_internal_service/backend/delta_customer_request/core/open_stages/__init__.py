"""Composable open-ended stages for Delta request processing.

The workflow has three open-ended areas: history retrieval, issue analysis, and
material matching.  Material matching also has a row-level historical-material
relevance pre-filter because selected history cases may contain spares for
multiple unrelated faults. These modules expose independently switchable stages
so each area can choose textual rules, local models, LLM refinement, or hybrid
modes without overloading one global strategy flag.
"""

from .history import HistoryStageResult, run_history_stage
from .issue import IssueStageResult, run_issue_stage
from .material_relevance import MaterialRelevanceStageResult, run_material_relevance_stage
from .material import MaterialStageResult, run_material_stage

__all__ = [
    "HistoryStageResult",
    "IssueStageResult",
    "MaterialRelevanceStageResult",
    "MaterialStageResult",
    "run_history_stage",
    "run_issue_stage",
    "run_material_relevance_stage",
    "run_material_stage",
]
