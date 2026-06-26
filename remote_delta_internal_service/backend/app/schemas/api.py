"""Pydantic schemas shared by the API routes and tests.

These schemas are intentionally close to the HTTP contract so the mini program,
admin page, and integration tests can all rely on one documented structure.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    """Credential payload for internal operators.

    Internal users sign in with their enterprise WeCom ``userid`` plus the MVP
    password. When the account has more than one role, either pass
    ``target_role`` on the first login or complete ``POST /api/auth/switch-role``
    after obtaining any valid session token for the same ``userid``.
    """

    user_id: str
    password: str
    target_role: str | None = None


class LoginResponse(BaseModel):
    """Token payload returned after a successful internal login or role switch."""

    access_token: str = ''
    token_type: str = 'bearer'
    user_id: str
    name: str
    role: str = ''
    need_role_selection: bool = False
    available_roles: list[str] = Field(default_factory=list)


class SwitchRoleRequest(BaseModel):
    """Select another activated role for the same ``userid`` using an existing token."""

    role: str


class RepairRequestCreate(BaseModel):
    """Customer repair request payload submitted from the mini program or browser portal.

    `vehicle_plate` is optional because not every request involves a car, but
    storing it explicitly keeps parking or gate-access context out of the free
    text description and makes dispatcher review easier. `service_suspension`
    records whether the vehicle is stopped by the fault; the Delta processor
    uses that signal when ranking urgency.
    """

    customer_name: str = Field(default='', max_length=64)
    customer_phone: str = Field(default='', max_length=32)
    vehicle_plate: str = Field(default='', max_length=32)
    location: str = Field(default='', max_length=255)
    problem_type: str = Field(default='', max_length=128)
    problem_desc: str = Field(min_length=1)
    service_suspension: bool = False
    attachments: list[str] = Field(default_factory=list)
    wechat_openid: str = ''


class RepairRequestSummary(BaseModel):
    """Shared request summary returned to mini-program and internal pages."""

    id: int
    request_no: str
    customer_name: str
    customer_phone: str
    vehicle_plate: str
    location: str
    problem_type: str
    problem_desc: str
    service_suspension: bool = False
    status: str
    selected_plan_code: str | None
    created_at: str
    updated_at: str


class AttachmentUploadResponse(BaseModel):
    """Uploaded attachment metadata returned to the mini program.

    The client stores the returned public URL inside `RepairRequestCreate` so the
    request payload stays simple while still preserving enough metadata for later
    replacement with cloud storage.
    """

    name: str
    url: str
    size: int


class PlanContent(BaseModel):
    plan_code: str
    title: str
    summary: str
    engineer_name: str
    engineer_wecom_userid: str
    scheduled_at: str
    task_content: str


class ReviewDecisionSubmit(BaseModel):
    decision_type: Literal['USE_A', 'USE_B', 'USE_C', 'CUSTOM']
    base_plan_code: str | None = None
    reviewer_name: str
    reviewer_user_id: str = ''
    comment: str = ''
    final_plan: dict | None = None


class RedispatchRequest(BaseModel):
    operator_name: str = 'admin'
    engineer_name: str
    engineer_wecom_userid: str = ''
    scheduled_at: str
    remark: str = ''
    task_content: str | None = None


class ScheduleAdjustmentSubmit(BaseModel):
    """Drag-and-drop schedule adjustment payload."""

    work_order_id: int
    target_engineer_name: str = ''
    target_engineer_userid: str = ''
    scheduled_date: str
    schedule_window: str
    reason: str = Field(default='', max_length=1000)


class ScheduleAdjustmentReview(BaseModel):
    """Admin decision payload for an engineer schedule adjustment request."""

    comment: str = ''


class ReprocessRequest(BaseModel):
    """Operator request to rerun the Delta processor for one repair request."""

    reason: str = 'manual_reprocess'


class WorkOrderProgressUpdate(BaseModel):
    """Engineer-side work-order status update.

    Engineers can move a work order from dispatched to in progress or done while
    attaching a short note that explains what happened on site.
    """

    status: Literal['IN_PROGRESS', 'DONE']
    remark: str = ''


class WorkOrderCancelRequest(BaseModel):
    """Administrator request used to cancel a not-yet-finished work order."""

    remark: str = ''


class PublicInternalUser(BaseModel):
    """Safe public subset of one configured internal account.

    Runtime config exposes these records to web clients so operator-facing forms
    can render stable engineer/admin choices without ever leaking passwords or
    other private configuration values. Each entry may include multiple roles.
    """

    userid: str
    name: str
    roles: list[str]


class PublicDeltaProcessorConfig(BaseModel):
    """Safe public flags that let clients align validation with backend mode."""

    enabled: bool = False
    requireVehiclePlate: bool = False


class RuntimeConfigResponse(BaseModel):
    """Safe runtime payload shared by browser and mini-program clients."""

    appName: str
    browserOrigin: str
    publicOrigin: str
    apiBaseUrl: str
    opsBaseUrl: str
    adminBaseUrl: str
    engineerBaseUrl: str
    customerBaseUrl: str
    reviewEntryUrl: str
    requestStatuses: list[str]
    workOrderStatuses: list[str]
    deltaProcessor: PublicDeltaProcessorConfig = Field(default_factory=PublicDeltaProcessorConfig)
    internalUsers: list[PublicInternalUser] = Field(default_factory=list)
