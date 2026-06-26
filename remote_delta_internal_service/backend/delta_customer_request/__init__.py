"""Embeddable backend service for Delta customer repair requests.

`delta_customer_request` is the stable service-facing package that wraps the
verified `delta_customer_request.core` workflow stages with backend-friendly boundaries: request
payloads are passed as dictionaries or dataclasses, reference data is supplied
as a snapshot/provider, and results are returned as JSON-serializable objects
instead of being discovered through local files.
"""

from __future__ import annotations

from .config import (
    HistoryRetrievalStageConfig,
    IssueAnalysisStageConfig,
    LLMConfig,
    MatchingConfig,
    MaterialMatchingStageConfig,
    OpenAnalysisConfig,
    ProposalPolicyConfig,
    SemanticConfig,
    ServiceConfig,
)
from .models import CustomerRequest, WorkflowResult
from .reference_data.csv_loader import CsvReferenceDataProvider
from .reference_data.excel_loader import ExcelReferenceDataProvider
from .reference_data.jiandaoyun_loader import JiandaoyunReferenceDataProvider
from .reference_data.models import ReferenceDataSnapshot
from .reference_data.sqlite_jiandaoyun import SqliteJiandaoyunReferenceDataProvider
from .service import process_customer_request

__all__ = [
    "CustomerRequest",
    "CsvReferenceDataProvider",
    "ExcelReferenceDataProvider",
    "HistoryRetrievalStageConfig",
    "IssueAnalysisStageConfig",
    "JiandaoyunReferenceDataProvider",
    "LLMConfig",
    "MatchingConfig",
    "MaterialMatchingStageConfig",
    "OpenAnalysisConfig",
    "ProposalPolicyConfig",
    "ReferenceDataSnapshot",
    "SemanticConfig",
    "ServiceConfig",
    "SqliteJiandaoyunReferenceDataProvider",
    "WorkflowResult",
    "process_customer_request",
]
