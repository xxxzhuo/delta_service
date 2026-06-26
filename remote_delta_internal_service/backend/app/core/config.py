"""Configuration loading for the repair request MVP.

This module centralizes all runtime settings so the backend, worker, and test
suite read from the same YAML file. The loader also derives repeated URLs from
one public origin, which keeps the operator-facing configuration small and
avoids copy-pasting the same domain into multiple sections.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self
import os

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from app.core.config_loader import load_raw_config_dict  # re-exported for callers
from app.core.env_overrides import validate_required_secrets

__all__ = ['load_raw_config_dict', 'get_settings', 'reset_settings_cache', 'Settings']


def _normalize_path(path: str) -> str:
    """Normalize URL path fragments used in derived runtime settings."""

    path = (path or '/').strip()
    if not path.startswith('/'):
        path = '/' + path
    return path.rstrip('/') or '/'


def _join_url(base: str, path: str) -> str:
    """Join a public origin with a relative path without duplicate slashes."""

    return f"{base.rstrip('/')}{_normalize_path(path)}"


class AppSettings(BaseModel):
    name: str
    env: str = 'dev'
    timezone: str = 'Asia/Shanghai'
    log_level: str = 'INFO'


class ServerSettings(BaseModel):
    """Shared public entry settings for browser pages, APIs, and phone testing.

    `public_origin` is the exact externally reachable origin configured by the
    operator. The service does not infer `sslip.io` or alternate hostnames; if a
    temporary hostname is desired, put the full value in the config or
    `DELTAEV_PUBLIC_ORIGIN`.

    `ops_base_path` is the dispatcher-facing internal portal. `admin_base_path` is
    a separate admin-only portal so one person can hold multiple roles without
    mixing session state in a single browser surface. `customer_base_path` is the
    browser-only customer portal that mirrors the mini-program flows (方案 B).
    """

    public_origin: str
    api_base_path: str = '/api'
    ops_base_path: str = '/ops'
    admin_base_path: str = '/admin'
    engineer_base_path: str = '/engineer'
    customer_base_path: str = '/customer'
    review_page_hash: str = '#reviews'
    backend_host: str = '0.0.0.0'
    backend_port: int = 18080
    ops_web_port: int = 18081
    caddy_http_port: int = 80
    caddy_https_port: int = 443

    @property
    def client_origin(self) -> str:
        """Return the exact configured origin used for client-facing URLs."""

        return self.public_origin

    @property
    def api_base_url(self) -> str:
        """Return the public API base URL derived from the shared origin."""

        return _join_url(self.client_origin, self.api_base_path)

    @property
    def ops_base_url(self) -> str:
        """Return the dispatcher portal base URL derived from the shared origin."""

        return _join_url(self.client_origin, self.ops_base_path)

    @property
    def admin_base_url(self) -> str:
        """Return the administrator-only portal base URL derived from the shared origin."""

        return _join_url(self.client_origin, self.admin_base_path)

    @property
    def review_entry_url(self) -> str:
        """Return the review landing page used in enterprise notifications."""

        return f"{self.admin_base_url}/{self.review_page_hash.lstrip('#')}" if not self.review_page_hash.startswith('#') else f"{self.admin_base_url}/{self.review_page_hash}"

    @property
    def engineer_base_url(self) -> str:
        """Return the engineer portal base URL derived from the shared origin."""

        return _join_url(self.client_origin, self.engineer_base_path)

    @property
    def customer_base_url(self) -> str:
        """Return the browser customer portal base URL derived from the shared origin."""

        return _join_url(self.client_origin, self.customer_base_path)


class DatabaseSettings(BaseModel):
    url: str
    echo_sql: bool = False


class BusinessDataSettings(BaseModel):
    """Runtime business-state persistence backend.

    `sqlalchemy` keeps the historical database behavior. `csv` runs the ORM on
    an in-memory SQLite database and persists all business tables to CSV after
    each commit, so production no longer depends on a SQLite file.
    """

    provider: Literal['sqlalchemy', 'csv'] = 'sqlalchemy'
    dir: str = '/mnt/data/services/delta_internal_service/.local/runtime/business-csv'


class StorageSettings(BaseModel):
    upload_dir: str
    public_upload_path: str = '/public/uploads'


InternalRole = Literal['admin', 'dispatcher', 'engineer']


class InternalPerson(BaseModel):
    """One internal operator identified by enterprise WeCom `userid`.

    A single person may hold multiple roles (for example dispatcher and engineer).
    The YAML file can express that either as one row with ``roles: [a, b]`` or as
    multiple legacy rows that share the same ``userid`` (merged at load time).
    """

    userid: str
    name: str
    roles: list[InternalRole]
    password: str

    def has_role(self, role: str) -> bool:
        """Return whether this person is allowed to activate the given session role."""

        return role in self.roles


class _InternalUserYamlRow(BaseModel):
    """One YAML row before merging duplicate ``userid`` entries into `InternalPerson`."""

    userid: str
    name: str
    password: str
    role: InternalRole | None = None
    roles: list[InternalRole] | None = None

    @model_validator(mode='after')
    def _normalize_roles(self) -> Self:
        if self.roles:
            return self
        if self.role is not None:
            object.__setattr__(self, 'roles', [self.role])
            return self
        raise ValueError('Each security.internal_users row must set `role` or `roles`')


class SecuritySettings(BaseModel):
    """Security and internal account settings for the MVP.

    The MVP does not integrate with enterprise SSO yet, so internal users log in
    with a local password while using their enterprise WeCom `userid` as the
    canonical identity. Operators may list the same ``userid`` more than once to
    attach multiple roles; those rows are merged into one `InternalPerson` as long
    as ``name`` and ``password`` stay consistent.
    """

    jwt_secret: str
    internal_users: list[_InternalUserYamlRow] = Field(default_factory=list)
    _persons: list[InternalPerson] = PrivateAttr(default_factory=list)

    @model_validator(mode='after')
    def _merge_internal_persons(self) -> Self:
        """Merge YAML rows that share the same ``userid`` into one multi-role person."""

        merged: dict[str, dict[str, Any]] = {}
        for row in self.internal_users:
            uid = row.userid.strip()
            if not uid:
                raise ValueError('internal user userid cannot be empty')
            roles = list(row.roles or [])
            if uid not in merged:
                merged[uid] = {'name': row.name, 'password': row.password, 'roles': list(roles)}
                continue
            bucket = merged[uid]
            if bucket['password'] != row.password or bucket['name'] != row.name:
                raise ValueError(
                    f'Inconsistent name/password for duplicated userid {uid!r}; merge roles in one row or align credentials',
                )
            for r in roles:
                if r not in bucket['roles']:
                    bucket['roles'].append(r)
        self._persons = [
            InternalPerson(userid=uid, name=data['name'], roles=list(data['roles']), password=data['password'])
            for uid, data in merged.items()
        ]
        return self

    @property
    def internal_persons(self) -> list[InternalPerson]:
        """Return merged internal accounts (one entry per ``userid``)."""

        return self._persons

    def find_person(self, userid: str) -> InternalPerson | None:
        """Return the configured person for one enterprise ``userid``."""

        needle = (userid or '').strip()
        if not needle:
            return None
        return next((p for p in self._persons if p.userid == needle), None)

    def find_user_by_name(self, name: str, role: str | None = None) -> InternalPerson | None:
        """Return one configured person by display name.

        This lookup is mainly used to keep UI-submitted engineer assignments in
        sync with the canonical ``userid`` stored in config. The optional role
        filter avoids cross-role ambiguities when different personas could share
        a similar display name later.
        """

        normalized_name = (name or '').strip()
        if not normalized_name:
            return None
        for person in self._persons:
            if role and not person.has_role(role):
                continue
            if person.name == normalized_name:
                return person
        return None


class WeChatMiniProgramSettings(BaseModel):
    app_id: str
    app_secret: str
    enable_real_login: bool = False
    devtools_disable_domain_check: bool = False


class WeComTargetSpecSettings(BaseModel):
    """One WeCom delivery target for shared ``wecom_notify`` profiles."""

    type: Literal['user', 'party', 'tag', 'app_chat', 'webhook']
    ids: list[str] = Field(default_factory=list)
    chatid: str = ''
    url: str = ''


class WeComSettings(BaseModel):
    """Enterprise WeCom application parameters used for outbound messages and callbacks.

    Whether the deployment actually calls WeCom APIs or exposes the callback routes
    is controlled solely by ``notifications.provider == 'wecom'``. This block only
    carries credentials and copy; omitting ``token`` / ``aes_key`` keeps the HTTP
    callback disabled even when the provider is ``wecom``.

    ``review_reminder_targets`` / ``work_order_targets`` accept structured targets
    (user, party, tag, app_chat, webhook). Legacy ``review_receivers`` and
    ``default_work_order_receivers`` remain supported as user-only shorthand.
    """

    corp_id: str = ''
    agent_id: str = ''
    agent_secret: str = ''
    token: str = ''
    aes_key: str = ''
    review_receivers: list[str] = Field(default_factory=list)
    default_work_order_receivers: list[str] = Field(default_factory=list)
    review_reminder_targets: list[WeComTargetSpecSettings] = Field(default_factory=list)
    work_order_targets: list[WeComTargetSpecSettings] = Field(default_factory=list)
    review_card_title: str = '新的维修请求待审核'
    work_order_card_title: str = '新的维修工单'
    redispatch_card_title: str = '工单已重新派发'
    cancel_card_title: str = '工单已取消'


class NotificationSettings(BaseModel):
    """Cross-provider notification settings used by the MVP.

    `provider` switches the runtime transport without changing business code.
    This allows local phone testing through personal WeChat while keeping the
    production-oriented WeCom path ready for later rollout.
    """

    provider: Literal['mock', 'wecom'] = 'mock'
    work_order_provider: Literal['', 'mock', 'wecom'] = ''
    button_text: str = '查看详情'


class ServerChanSettings(BaseModel):
    """Personal WeChat debug notification settings via Server酱."""

    send_key: str = ''
    channel: str = ''
    openid: str = ''
    title_prefix: str = '[维修系统]'


class MockPlan(BaseModel):
    plan_code: str
    title: str
    summary: str
    engineer_name: str
    engineer_wecom_userid: str
    scheduled_at: str
    task_content: str


class MockProcessorSettings(BaseModel):
    enabled: bool = True
    auto_process_delay_seconds: int = 1
    plans: list[MockPlan]


class DeltaProcessorMatchingSettings(BaseModel):
    """Matching thresholds passed into the vendored Delta processor.

    These fields mirror ``delta_customer_request.config.MatchingConfig`` but stay
    inside the host application's Pydantic settings tree so YAML and tests can
    configure the worker without importing the business package during config
    validation.
    """

    history_similarity_threshold: float = 0.45
    history_similarity_floor: float = 0.15
    history_similarity_step: float = 0.15
    material_match_threshold: float = 0.6
    max_similar_records: int = 25


class DeltaProcessorProposalPolicySettings(BaseModel):
    """Proposal-generation constants passed into the Delta processor."""

    travel_cost_per_km: float = 1.5
    distance_included_km: float = 100.0
    urgent_emergency_threshold: int = 8
    urgent_sum_threshold: int = 15
    default_reorder_days_text: str = '15-45'


class DeltaProcessorSemanticSettings(BaseModel):
    """Semantic search settings shared by Delta strategy variants.

    Production defaults use the local bge-m3 SentenceTransformers model. Test
    and lightweight deployments may still override the provider to ``textual``.
    """

    enabled: bool = True
    embedding_provider: Literal['textual', 'sentence_transformers'] = 'sentence_transformers'
    embedding_model: str = 'BAAI/bge-m3'
    reranker_provider: Literal['none', 'textual', 'bge'] = 'textual'
    index_backend: Literal['memory', 'faiss', 'sklearn'] = 'sklearn'
    cache_dir: str = '/tmp/repair-mvp/semantic-cache'
    top_k_history: int = 10
    top_k_materials: int = 5


class DeltaProcessorLLMSettings(BaseModel):
    """LLM provider settings for retrieval-augmented and LLM-led strategies."""

    provider: Literal['fake', 'openai_compatible', 'ollama', 'llama_cpp', 'local_transformers'] = 'fake'
    model: str = 'qwen3.7'
    base_url: str = ''
    api_key: str = ''
    timeout_seconds: float = 60
    fallback_to_textual: bool = True
    require_json: bool = True


OpenStageModeLiteral = Literal['textual_rule', 'local_model', 'textual_llm', 'local_model_llm', 'llm_only']


class DeltaProcessorHistoryRetrievalStageSettings(BaseModel):
    """Independent mode settings for historical evidence retrieval."""

    mode: OpenStageModeLiteral = 'textual_rule'
    top_k_raw: int = 20
    top_k_context: int = 5
    weak_case_delta: float = 0.06
    allow_conflict_cases_in_context: bool = False


class DeltaProcessorIssueAnalysisStageSettings(BaseModel):
    """Independent mode settings for issue analysis and LLM summarization."""

    mode: OpenStageModeLiteral = 'textual_rule'
    prompt_profile: str = 'concise'
    save_intermediate_steps: bool = True
    max_context_cases: int = 5
    summary_output_level: str = 'concise'


class DeltaProcessorMaterialMatchingStageSettings(BaseModel):
    """Independent mode settings for material matching and ambiguity handling."""

    mode: OpenStageModeLiteral = 'textual_rule'
    candidate_top_k: int = 5
    ambiguity_margin: float = 0.08
    require_code_map_match: bool = True
    mark_similar_materials: bool = True
    save_candidate_trace: bool = True


class DeltaProcessorOpenAnalysisSettings(BaseModel):
    """Per-open-stage mode switches for Delta analysis.

    This block is the only supported selector for open-ended Delta logic. Each
    stage can be tested independently, so deployment configs should change the
    stage mode that needs experimentation instead of using a coarse global
    strategy flag.
    """

    history_retrieval: DeltaProcessorHistoryRetrievalStageSettings = Field(default_factory=DeltaProcessorHistoryRetrievalStageSettings)
    issue_analysis: DeltaProcessorIssueAnalysisStageSettings = Field(default_factory=DeltaProcessorIssueAnalysisStageSettings)
    material_matching: DeltaProcessorMaterialMatchingStageSettings = Field(default_factory=DeltaProcessorMaterialMatchingStageSettings)


class DeltaProcessorSettings(BaseModel):
    """Configuration for the real Delta customer-request processor.

    The MVP keeps mock processing as the default so existing local deployments
    and tests do not need reference Excel files. Enabling this block switches the
    worker to the vendored ``delta_customer_request`` package while still keeping
    human review as the final dispatch gate.
    """

    model_config = ConfigDict(extra='forbid')

    enabled: bool = False
    mode: Literal['mock', 'delta'] = 'mock'
    reference_data_provider: Literal['excel', 'csv', 'jiandaoyun', 'jiandaoyun_sqlite'] = 'excel'
    reference_data_dir: str = '/data/delta-reference'
    artifact_mode: Literal['none', 'memory', 'filesystem', 'object_store'] = 'none'
    agent_mode: Literal['deterministic', 'llm', 'hybrid'] = 'deterministic'
    refresh_interval_seconds: int = 21600
    require_vehicle_plate: bool = True
    auto_dispatch_completed: bool = False
    matching: DeltaProcessorMatchingSettings = Field(default_factory=DeltaProcessorMatchingSettings)
    proposal_policy: DeltaProcessorProposalPolicySettings = Field(default_factory=DeltaProcessorProposalPolicySettings)
    open_analysis: DeltaProcessorOpenAnalysisSettings = Field(default_factory=DeltaProcessorOpenAnalysisSettings)
    semantic: DeltaProcessorSemanticSettings = Field(default_factory=DeltaProcessorSemanticSettings)
    llm: DeltaProcessorLLMSettings = Field(default_factory=DeltaProcessorLLMSettings)


class JiandaoyunSettings(BaseModel):
    """Jiandaoyun Open API settings for reference-data snapshots."""

    api_key: str = ''
    host: str = 'https://api.jiandaoyun.com/api'
    app_id: str = ''
    forms: dict[str, str] = Field(default_factory=dict)
    field_map: dict[str, dict[str, str]] = Field(default_factory=dict)
    cache_path: str = '/tmp/repair-mvp/jdy-reference-cache/latest.json'
    local_db_path: str = '/mnt/data/services/delta_internal_service/.local/runtime/jdy-reference.db'
    snapshot_db_path: str = ''
    page_size: int = 100
    strict_validation: bool = False


class WorkerSettings(BaseModel):
    """Background job execution settings.

    `mode` controls where pending `async_jobs` are consumed:

    * `embedded` starts a lightweight worker loop inside the API process. This is
      the default for local and small single-service deployments.
    * `external` keeps the historical split-process deployment where
      `python -m worker.runner` owns polling.
    * `manual` disables automatic polling and leaves only `/api/internal/worker/run-once`,
      which keeps integration tests deterministic.
    """

    mode: Literal['embedded', 'external', 'manual'] = 'embedded'
    poll_interval_seconds: float = 2
    batch_size: int = 10
    max_retry: int = 3


class AdminFiltersSettings(BaseModel):
    request_statuses: list[str] = Field(default_factory=list)
    work_order_statuses: list[str] = Field(default_factory=list)


class DeploymentSettings(BaseModel):
    use_docker_compose: bool = True
    backend_container_name: str = 'repair-mvp-api'
    worker_container_name: str = 'repair-mvp-worker'
    ops_web_container_name: str = 'repair-mvp-ops'
    proxy_container_name: str = 'repair-mvp-proxy'
    data_dir: str = '/data/repair-mvp'


class ObservabilitySettings(BaseModel):
    enable_request_log: bool = True
    enable_wecom_log: bool = True
    retain_notification_days: int = 30


class ApiProtectionSettings(BaseModel):
    enable_rate_limit: bool = True
    rate_limit_per_minute: int = 300
    timeout_seconds: float = 30.0


class Settings(BaseModel):
    app: AppSettings
    server: ServerSettings
    database: DatabaseSettings
    business_data: BusinessDataSettings = Field(default_factory=BusinessDataSettings)
    storage: StorageSettings
    security: SecuritySettings
    wechat_miniprogram: WeChatMiniProgramSettings
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    wecom: WeComSettings
    serverchan: ServerChanSettings = Field(default_factory=ServerChanSettings)
    mock_processor: MockProcessorSettings
    delta_processor: DeltaProcessorSettings = Field(default_factory=DeltaProcessorSettings)
    jiandaoyun: JiandaoyunSettings = Field(default_factory=JiandaoyunSettings)
    worker: WorkerSettings
    admin_filters: AdminFiltersSettings
    deployment: DeploymentSettings
    observability: ObservabilitySettings
    api_protection: ApiProtectionSettings = Field(default_factory=ApiProtectionSettings)

    @property
    def attachment_base_url(self) -> str:
        """Return the public upload base URL derived from the shared origin."""

        return _join_url(self.server.client_origin, self.storage.public_upload_path)

    @property
    def miniprogram_request_base_url(self) -> str:
        """Return the mini-program request base URL derived from the API path."""

        return self.server.api_base_url

    @property
    def wecom_message_base_url(self) -> str:
        """Return the WeCom message base URL derived from the ops portal path."""

        return self.server.ops_base_url


def get_repo_root() -> Path:
    """Return the repository root.

    The backend lives under `backend/app`, so walking three parents reaches the
    workspace root where the shared deployment config is stored.
    """

    return Path(__file__).resolve().parents[3]


def get_default_config_path() -> Path:
    """Return the default configuration file path used by local runs."""

    return get_repo_root() / 'deploy' / 'config' / 'app-config.yaml'


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings from the shared YAML configuration file.

    Structure and internal-user MVP passwords live in ``deploy/config/app-config.yaml``
    (passwords will move to the database later). API keys and JWT material come from
    ``deploy/.env`` (see ``deploy/.env.example``). The settings are cached because every request,
    worker cycle, and test helper reads from the same source. Tests call
    ``reset_settings_cache()`` when they need to swap to a temporary configuration
    file.
    """

    raw = load_raw_config_dict()
    validate_required_secrets(raw)
    return Settings.model_validate(raw)


def reset_settings_cache() -> None:
    """Clear cached settings so tests or scripts can reload configuration."""

    get_settings.cache_clear()


def build_public_runtime_config(settings: Settings) -> dict[str, Any]:
    """Expose a small safe subset of runtime config to browser clients."""

    return {
        'appName': '维修请求处理系统',
        'browserOrigin': settings.server.public_origin,
        'publicOrigin': settings.server.client_origin,
        'apiBaseUrl': settings.server.api_base_url,
        'opsBaseUrl': settings.server.ops_base_url,
        'adminBaseUrl': settings.server.admin_base_url,
        'engineerBaseUrl': settings.server.engineer_base_url,
        'customerBaseUrl': settings.server.customer_base_url,
        'reviewEntryUrl': settings.server.review_entry_url,
        'requestStatuses': settings.admin_filters.request_statuses,
        'workOrderStatuses': settings.admin_filters.work_order_statuses,
        'deltaProcessor': {
            'enabled': settings.delta_processor.enabled and settings.delta_processor.mode == 'delta',
            'requireVehiclePlate': settings.delta_processor.require_vehicle_plate,
        },
        'internalUsers': [],
    }
