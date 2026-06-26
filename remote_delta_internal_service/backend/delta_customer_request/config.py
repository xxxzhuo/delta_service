"""Service configuration for the embeddable Delta customer-request backend.

External backend use needs explicit knobs for matching, proposal policy,
artifacts, agent selection, and each open-ended analysis stage.  Because the
service has not had a production deployment yet, the public analysis selector is
the three-stage ``open_analysis`` block only; older coarse strategy fields were
removed to avoid conflicting runtime traces.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from delta_customer_request.core.config import WorkflowConfig


ArtifactMode = Literal["none", "memory", "filesystem", "object_store"]
AgentMode = Literal["deterministic", "llm", "hybrid"]
OpenStageMode = Literal["textual_rule", "local_model", "textual_llm", "local_model_llm", "llm_only"]


@dataclass(frozen=True)
class MatchingConfig:
    """Tunable thresholds for history and material matching.

    Material matching defaults are intentionally conservative: uncertain
    current-vehicle parts matches should be reviewed by the dispatcher instead
    of silently entering a generated order.
    """

    history_similarity_threshold: float = 0.45
    history_similarity_floor: float = 0.15
    history_similarity_step: float = 0.15
    material_match_threshold: float = 0.6
    max_similar_records: int = 25


@dataclass(frozen=True)
class ProposalPolicyConfig:
    """Business constants used for proposal generation and selection."""

    travel_cost_per_km: float = 1.5
    distance_included_km: float = 100.0
    urgent_emergency_threshold: int = 8
    urgent_sum_threshold: int = 15
    default_reorder_days_text: str = "15-45"


@dataclass(frozen=True)
class SemanticConfig:
    """Semantic search provider settings for local-model open-stage modes.

    Production defaults use the local bge-m3 SentenceTransformers model. Tests
    and lightweight deployments can still override the provider to ``textual``.
    """

    enabled: bool = True
    embedding_provider: str = "sentence_transformers"
    embedding_model: str = "BAAI/bge-m3"
    reranker_provider: str = "textual"
    index_backend: str = "sklearn"
    cache_dir: str = "/tmp/repair-mvp/semantic-cache"
    top_k_history: int = 10
    top_k_materials: int = 5


@dataclass(frozen=True)
class LLMConfig:
    """LLM provider settings for LLM-assisted open-stage modes."""

    provider: str = "fake"
    model: str = "qwen3.7"
    base_url: str = ""
    api_key: str = ""
    timeout_seconds: float = 60
    fallback_to_textual: bool = True
    require_json: bool = True


@dataclass(frozen=True)
class HistoryRetrievalStageConfig:
    """Mode and thresholds for the historical-evidence open stage."""

    mode: OpenStageMode = "textual_rule"
    top_k_raw: int = 20
    top_k_context: int = 5
    weak_case_delta: float = 0.06
    allow_conflict_cases_in_context: bool = False


@dataclass(frozen=True)
class IssueAnalysisStageConfig:
    """Mode and output policy for open-ended issue analysis."""

    mode: OpenStageMode = "textual_rule"
    prompt_profile: str = "concise"
    save_intermediate_steps: bool = True
    max_context_cases: int = 5
    summary_output_level: str = "concise"


@dataclass(frozen=True)
class MaterialMatchingStageConfig:
    """Mode and ambiguity policy for material-name matching."""

    mode: OpenStageMode = "textual_rule"
    candidate_top_k: int = 5
    ambiguity_margin: float = 0.08
    require_code_map_match: bool = True
    mark_similar_materials: bool = True
    save_candidate_trace: bool = True


@dataclass(frozen=True)
class OpenAnalysisConfig:
    """Independent mode switches for the three open-ended Delta stages."""

    history_retrieval: HistoryRetrievalStageConfig = field(default_factory=HistoryRetrievalStageConfig)
    issue_analysis: IssueAnalysisStageConfig = field(default_factory=IssueAnalysisStageConfig)
    material_matching: MaterialMatchingStageConfig = field(default_factory=MaterialMatchingStageConfig)


@dataclass(frozen=True)
class ServiceConfig:
    """Top-level service configuration for one request-processing call.

    The config is intentionally small and serializable so an external backend
    can build it from environment/application settings.  The legacy alias flag
    keeps current statement-derived field names available while the public API
    gains corrected names such as `emergency_grade` and `fastest_response`.
    """

    matching: MatchingConfig = field(default_factory=MatchingConfig)
    proposal_policy: ProposalPolicyConfig = field(default_factory=ProposalPolicyConfig)
    artifact_mode: ArtifactMode = "none"
    agent_mode: AgentMode = "deterministic"
    open_analysis: OpenAnalysisConfig = field(default_factory=OpenAnalysisConfig)
    semantic: SemanticConfig = field(default_factory=SemanticConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    emit_legacy_aliases: bool = True

    def to_delta_workflow_config(self) -> WorkflowConfig:
        """Translate service config into the existing v2 stage config."""

        return WorkflowConfig(
            travel_cost_per_km=self.proposal_policy.travel_cost_per_km,
            distance_included_km=self.proposal_policy.distance_included_km,
            similarity_threshold=self.matching.history_similarity_threshold,
            similarity_floor=self.matching.history_similarity_floor,
            similarity_step=self.matching.history_similarity_step,
            material_match_threshold=self.matching.material_match_threshold,
            max_similar_records=self.matching.max_similar_records,
        )
