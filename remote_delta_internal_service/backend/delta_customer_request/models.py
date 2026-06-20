"""Public request/result models for the Delta customer-request service.

These dataclasses are deliberately dependency-light so the package can be moved
into an external backend without requiring a specific web framework.  A FastAPI
or Flask layer can convert its own request objects into `CustomerRequest` and
return `WorkflowResult.to_dict()` directly to the frontend.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from delta_customer_request.core.io.excel_io import bool_from_value
from delta_customer_request.core.schemas import RequestPayload
from delta_customer_request.core.vehicle_plate import normalize_vehicle_plate

from .errors import WorkflowErrorPayload


WorkflowStatus = Literal["completed", "human_fallback", "waiting_spare", "failed"]


@dataclass(frozen=True)
class CustomerRequest:
    """Frontend-facing request payload for a Delta after-sales repair request."""

    request_id: str
    request_date: str
    car_id: str
    description: str
    service_suspension: bool

    def to_delta_request(self) -> RequestPayload:
        """Convert to the existing v2 request contract used by stage functions."""

        return RequestPayload(
            request_id=self.request_id,
            request_date=self.request_date,
            car_id=self.car_id,
            description=self.description,
            service_suspension=self.service_suspension,
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable request shape."""

        return asdict(self)


@dataclass
class WorkflowTrace:
    """Trace data returned with each service result for audit/debugging."""

    trace_id: str | None = None
    data_snapshot_id: str | None = None
    warnings: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    artifacts: dict[str, str] = field(default_factory=dict)


@dataclass
class WorkflowResult:
    """Top-level result returned to an external backend or frontend API."""

    status: WorkflowStatus
    request_id: str | None = None
    trace: WorkflowTrace = field(default_factory=WorkflowTrace)
    order: dict[str, Any] | None = None
    human_fallback: dict[str, Any] | None = None
    waiting_spare: dict[str, Any] | None = None
    analysis: dict[str, Any] | None = None
    errors: list[WorkflowErrorPayload] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Return the stable JSON response envelope for the frontend."""

        return {
            "status": self.status,
            "trace_id": self.trace.trace_id,
            "data_snapshot_id": self.trace.data_snapshot_id,
            "request_id": self.request_id,
            "order": self.order,
            "human_fallback": self.human_fallback,
            "waiting_spare": self.waiting_spare,
            "analysis": self.analysis,
            "warnings": list(self.trace.warnings),
            "decisions": list(self.trace.decisions),
            "artifacts": dict(self.trace.artifacts),
            "errors": [error.to_dict() for error in self.errors],
        }


def parse_customer_request(payload: CustomerRequest | dict[str, Any]) -> CustomerRequest:
    """Normalize a frontend request dict or `CustomerRequest` instance.

    The existing statement also allowed a wrapper object containing a `request`
    key, so the service preserves that shape.  Missing fields are reported by
    the service layer as structured `REQUEST_INVALID` errors.
    """

    if isinstance(payload, CustomerRequest):
        return payload
    raw = payload.get("request") if isinstance(payload.get("request"), dict) else payload
    required = ["request_id", "request_date", "car_id", "description", "service_suspension"]
    missing = [field_name for field_name in required if field_name not in raw]
    if missing:
        from .errors import CustomerRequestServiceError, error_payload

        raise CustomerRequestServiceError(
            error_payload(
                code="REQUEST_INVALID",
                stage="request_validation",
                message=f"Request missing required fields: {', '.join(missing)}",
                user_message="售后请求缺少必要字段，请检查前端提交内容。",
                requires_human_review=False,
                details={"missing_fields": missing},
            )
        )
    return CustomerRequest(
        request_id=str(raw["request_id"]).strip(),
        request_date=str(raw["request_date"]).strip(),
        car_id=normalize_vehicle_plate(raw["car_id"]),
        description=str(raw["description"]).strip(),
        service_suspension=bool_from_value(raw["service_suspension"]),
    )
