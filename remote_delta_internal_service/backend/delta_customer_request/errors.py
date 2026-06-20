"""Structured errors for the Delta customer-request service API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class WorkflowErrorPayload:
    """JSON-serializable error payload returned to API callers."""

    code: str
    stage: str
    message: str
    user_message: str
    retryable: bool = False
    requires_human_review: bool = False
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return the public error shape used by `WorkflowResult`."""

        return {
            "code": self.code,
            "stage": self.stage,
            "message": self.message,
            "user_message": self.user_message,
            "retryable": self.retryable,
            "requires_human_review": self.requires_human_review,
            "details": dict(self.details),
        }


class CustomerRequestServiceError(Exception):
    """Exception carrying a stable backend-service error payload."""

    def __init__(self, payload: WorkflowErrorPayload) -> None:
        super().__init__(payload.message)
        self.payload = payload


def error_payload(
    *,
    code: str,
    stage: str,
    message: str,
    user_message: str | None = None,
    retryable: bool = False,
    requires_human_review: bool = False,
    details: dict[str, Any] | None = None,
) -> WorkflowErrorPayload:
    """Build a structured error with safe defaults for service responses."""

    return WorkflowErrorPayload(
        code=code,
        stage=stage,
        message=message,
        user_message=user_message or message,
        retryable=retryable,
        requires_human_review=requires_human_review,
        details=details or {},
    )
