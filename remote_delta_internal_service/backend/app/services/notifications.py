"""Notification delivery helpers for the repair request MVP.

Business flows build human-readable payloads and target profiles. Enterprise WeCom
delivery is delegated to the shared ``wecom_notify`` package; Server酱 and mock
providers stay in this module for local phone debugging.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import json
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session
from wecom_notify import NotifyProfile, TextCardMessage, WeComCredentials, WeComNotifyClient

from app.core.timezone import beijing_now, beijing_today
from app.core.config import Settings, WeComTargetSpecSettings
from app.models.entities import NotificationLog, NotificationOutbox, RepairRequest, WorkOrder
from app.services.notification_mode import route_notification_targets
from app.services.wecom_targets import (
    WeComTargetSpec,
    build_notify_profile,
    resolve_work_order_target_specs,
    target_spec_from_userids,
)


def _admin_review_url(settings: Settings) -> str:
    """Return the admin review URL with a forced role hint for deep links."""

    base = settings.server.admin_base_url.rstrip('/')
    fragment = settings.server.review_page_hash.lstrip('#') or 'reviews'
    return f'{base}/?expected_role=admin#{fragment}'


def _engineer_work_order_url(settings: Settings, work_order_id: int) -> str:
    """Return the engineer portal deep link with a forced engineer role hint."""

    base = settings.server.engineer_base_url.rstrip('/')
    return f'{base}/?expected_role=engineer#/work-orders/{work_order_id}'


@dataclass
class NotificationResult:
    """Small return object describing how a notification send attempt ended."""

    status: str
    response_payload: dict


class NotificationService:
    """Send workflow notifications through a configured provider.

    Supported providers:
    - `mock`: write notification logs only, no network call
    - `wecom`: send through ``wecom_notify`` (user/party/tag/app_chat/webhook)
    - `serverchan`: send personal WeChat debug messages through Server酱
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._wecom_client: WeComNotifyClient | None = None

    def send_review_reminder(self, session: Session, request: RepairRequest) -> NotificationResult:
        payload = {
            'title': self.settings.wecom.review_card_title,
            'description': (
                f'请求编号：{request.request_no}\n'
                f'客户：{request.customer_name}\n'
                f'地点：{request.location}\n'
                '请进入处理台完成审核。'
            ),
            'url': _admin_review_url(self.settings),
        }
        return self._send_and_log(session, 'REVIEW_REMINDER', request.id, self._review_target_specs(), payload)

    def send_work_order_dispatch(self, session: Session, work_order: WorkOrder, is_redispatch: bool = False) -> NotificationResult:
        title = self.settings.wecom.redispatch_card_title if is_redispatch else self.settings.wecom.work_order_card_title
        payload = {
            'title': title,
            'description': (
                f'工单编号：{work_order.work_order_no}\n'
                f'工程师：{work_order.engineer_name}\n'
                f'时间：{work_order.scheduled_at}\n'
                f'任务：{work_order.task_content}'
            ),
            'url': _engineer_work_order_url(self.settings, work_order.id),
        }
        specs = resolve_work_order_target_specs(
            work_order.engineer_wecom_userid,
            explicit_specs=self._work_order_target_specs(),
            fallback_userids=self.settings.wecom.default_work_order_receivers,
        )
        return self._send_and_log(session, 'WORK_ORDER_DISPATCH', work_order.id, specs, payload)

    def send_work_order_cancelled(self, session: Session, work_order: WorkOrder) -> NotificationResult:
        payload = {
            'title': self.settings.wecom.cancel_card_title,
            'description': (
                f'工单编号：{work_order.work_order_no}\n'
                f'工程师：{work_order.engineer_name}\n'
                f'原计划时间：{work_order.scheduled_at}\n'
                '该工单已取消，请停止执行。'
            ),
            'url': _engineer_work_order_url(self.settings, work_order.id),
        }
        specs = resolve_work_order_target_specs(
            work_order.engineer_wecom_userid,
            explicit_specs=self._work_order_target_specs(),
            fallback_userids=self.settings.wecom.default_work_order_receivers,
        )
        return self._send_and_log(session, 'WORK_ORDER_CANCELLED', work_order.id, specs, payload)

    def send_schedule_changed(self, session: Session, work_order: WorkOrder, receiver_userids: list[str], reason: str = '') -> NotificationResult:
        payload = {
            'title': '工单排班已调整',
            'description': (
                f'工单编号：{work_order.work_order_no}\n'
                f'工程师：{work_order.engineer_name}\n'
                f'新时间：{work_order.scheduled_at}\n'
                f'调整原因：{reason or "排班调整"}'
            ),
            'url': _engineer_work_order_url(self.settings, work_order.id),
        }
        specs = target_spec_from_userids([item for item in receiver_userids if item])
        if not specs:
            specs = resolve_work_order_target_specs(
                work_order.engineer_wecom_userid,
                explicit_specs=self._work_order_target_specs(),
                fallback_userids=self.settings.wecom.default_work_order_receivers,
            )
        return self._send_and_log(session, 'WORK_ORDER_SCHEDULE_CHANGED', work_order.id, specs, payload)

    def _review_target_specs(self) -> list[WeComTargetSpec]:
        if self.settings.wecom.review_reminder_targets:
            return self._convert_target_settings(self.settings.wecom.review_reminder_targets)
        return target_spec_from_userids(self.settings.wecom.review_receivers or ['dispatch_admin'])

    def _work_order_target_specs(self) -> list[WeComTargetSpec]:
        if self.settings.wecom.work_order_targets:
            return self._convert_target_settings(self.settings.wecom.work_order_targets)
        return []

    @staticmethod
    def _convert_target_settings(rows: list[WeComTargetSpecSettings]) -> list[WeComTargetSpec]:
        return [WeComTargetSpec.model_validate(row.model_dump()) for row in rows]

    def _send_and_log(
        self,
        session: Session,
        biz_type: str,
        biz_id: int,
        target_specs: list[WeComTargetSpec],
        payload: dict,
    ) -> NotificationResult:
        """Queue one notification for asynchronous delivery by the worker."""

        target_specs, payload = route_notification_targets(self.settings, biz_type, target_specs, payload)
        legacy_receivers = self._legacy_receiver_list(target_specs)
        profile = build_notify_profile(target_specs)
        receiver_string = ','.join(legacy_receivers) or str(len(profile.targets))
        session.add(
            NotificationOutbox(
                biz_type=biz_type,
                biz_id=biz_id,
                receiver=receiver_string,
                target_specs_json=[item.model_dump() for item in target_specs],
                payload_json=payload,
                status='PENDING',
                next_attempt_at=beijing_now(),
            )
        )
        return NotificationResult(status='QUEUED', response_payload={'queued': True, 'receiver': receiver_string})

    def process_pending_notifications(self, session: Session, *, limit: int = 10, max_retry: int = 3) -> int:
        """Deliver queued notifications with bounded retries and backoff."""

        now = beijing_now()
        rows = session.scalars(
            select(NotificationOutbox)
            .where(NotificationOutbox.status == 'PENDING', NotificationOutbox.next_attempt_at <= now)
            .order_by(NotificationOutbox.next_attempt_at.asc(), NotificationOutbox.created_at.asc())
            .limit(limit)
        ).all()
        processed = 0
        for row in rows:
            processed += 1
            self._process_outbox_row(session, row, max_retry=max_retry)
        return processed

    def _process_outbox_row(self, session: Session, row: NotificationOutbox, *, max_retry: int) -> None:
        claimed = session.execute(
            update(NotificationOutbox)
            .where(NotificationOutbox.id == row.id, NotificationOutbox.status == 'PENDING')
            .values(status='RUNNING', last_error='')
        ).rowcount
        session.commit()
        if not claimed:
            return

        row = session.get(NotificationOutbox, row.id)
        if not row:
            return
        try:
            target_specs = [WeComTargetSpec.model_validate(item) for item in (row.target_specs_json or [])]
            result = self._deliver_and_log(session, row.biz_type, row.biz_id, row.receiver, target_specs, row.payload_json or {})
            if result.status in {'SENT', 'MOCKED'}:
                row.status = 'SENT'
                row.last_error = ''
            elif self._is_daily_quota_error(result.response_payload):
                row.status = 'PENDING'
                row.last_error = self._format_failure(result.response_payload)
                row.next_attempt_at = self._next_daily_quota_attempt()
            else:
                row.status = self._next_failed_status(row.retry_count, max_retry)
                row.retry_count += 1
                row.last_error = self._format_failure(result.response_payload)
                if row.status == 'PENDING':
                    row.next_attempt_at = self._next_attempt(row.retry_count)
            session.commit()
        except Exception as exc:  # pragma: no cover - defensive; provider paths handle expected failures.
            session.rollback()
            row = session.get(NotificationOutbox, row.id)
            if not row:
                return
            row.retry_count += 1
            row.status = 'FAILED' if row.retry_count >= max_retry else 'PENDING'
            row.last_error = str(exc)
            row.next_attempt_at = self._next_attempt(row.retry_count)
            self._write_log(
                session,
                row.biz_type,
                row.biz_id,
                row.receiver or 'notification',
                'notification',
                'FAILED',
                row.payload_json or {},
                {'error': str(exc), 'retry_count': row.retry_count},
            )
            session.commit()

    @staticmethod
    def _next_failed_status(current_retry_count: int, max_retry: int) -> str:
        return 'FAILED' if current_retry_count + 1 >= max_retry else 'PENDING'

    @staticmethod
    def _next_attempt(retry_count: int):
        delay_seconds = min(900, 60 * (2 ** max(0, retry_count - 1)))
        return beijing_now() + timedelta(seconds=delay_seconds)

    @staticmethod
    def _next_daily_quota_attempt():
        tomorrow = beijing_today() + timedelta(days=1)
        return beijing_now().replace(
            year=tomorrow.year,
            month=tomorrow.month,
            day=tomorrow.day,
            hour=0,
            minute=10,
            second=0,
            microsecond=0,
        )

    @staticmethod
    def _format_failure(payload: dict[str, Any]) -> str:
        if not payload:
            return 'notification delivery failed'
        parts: list[str] = []
        if payload.get('error'):
            parts.append(f"error={payload.get('error')}")
        if payload.get('status_code') is not None:
            parts.append(f"status_code={payload.get('status_code')}")
        if payload.get('response_body'):
            parts.append(f"response_body={payload.get('response_body')}")
        if parts:
            return ' | '.join(parts)[:2000]
        return str(payload)[:2000]

    @staticmethod
    def _is_daily_quota_error(payload: dict[str, Any]) -> bool:
        response_body = payload.get('response_body')
        if not response_body:
            return False
        body_text = str(response_body)
        try:
            parsed = json.loads(body_text)
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, dict) and (parsed.get('scode') == 471 or parsed.get('code') == 40001):
            body_text = f'{body_text} {parsed.get("message", "")} {parsed.get("info", "")}'
        return '超过当天的发送次数限制' in body_text or 'daily' in body_text.lower() and 'limit' in body_text.lower()

    def _deliver_and_log(
        self,
        session: Session,
        biz_type: str,
        biz_id: int,
        receiver_string: str,
        target_specs: list[WeComTargetSpec],
        payload: dict,
    ) -> NotificationResult:
        """Route one queued notification through the configured provider and log it."""

        profile = build_notify_profile(target_specs)
        provider = self._provider_for_delivery(biz_type, target_specs)
        if provider == 'mock':
            legacy_receivers = self._legacy_receiver_list(target_specs)
            return self._log_mock(session, biz_type, biz_id, receiver_string, payload, legacy_receivers or [receiver_string])
        if provider == 'wecom':
            return self._send_wecom(session, biz_type, biz_id, profile, payload)
        response_payload = {'error': f'unsupported provider: {provider}'}
        self._write_log(session, biz_type, biz_id, receiver_string, 'notification', 'FAILED', payload, response_payload)
        return NotificationResult(status='FAILED', response_payload=response_payload)

    def _provider_for_delivery(self, biz_type: str, target_specs: list[WeComTargetSpec]) -> str:
        if biz_type == 'WORK_ORDER_DISPATCH' and self.settings.notifications.work_order_provider:
            return self.settings.notifications.work_order_provider
        return self.settings.notifications.provider

    @staticmethod
    def _target_specs_are_wecom_deliverable(target_specs: list[WeComTargetSpec]) -> bool:
        if not target_specs:
            return False
        for spec in target_specs:
            if spec.type != 'user':
                return True
            valid_ids = [
                value.strip()
                for value in spec.ids
                if value.strip() and not value.strip().startswith('#')
            ]
            if valid_ids:
                return True
        return False

    @staticmethod
    def _legacy_receiver_list(specs: list[WeComTargetSpec]) -> list[str]:
        receivers: list[str] = []
        for spec in specs:
            if spec.type == 'user':
                receivers.extend(spec.ids)
        return receivers

    def _log_mock(
        self,
        session: Session,
        biz_type: str,
        biz_id: int,
        receiver_string: str,
        payload: dict,
        receivers: list[str],
    ) -> NotificationResult:
        response_payload = {'mocked': True, 'receivers': receivers}
        self._write_log(session, biz_type, biz_id, receiver_string, 'mock', 'MOCKED', payload, response_payload)
        return NotificationResult(status='MOCKED', response_payload=response_payload)

    def _get_wecom_client(self) -> WeComNotifyClient:
        if self._wecom_client is None:
            self._wecom_client = WeComNotifyClient(
                WeComCredentials(
                    corp_id=self.settings.wecom.corp_id,
                    agent_id=self.settings.wecom.agent_id,
                    agent_secret=self.settings.wecom.agent_secret,
                ),
            )
        return self._wecom_client

    def _send_wecom(
        self,
        session: Session,
        biz_type: str,
        biz_id: int,
        profile: NotifyProfile,
        payload: dict,
    ) -> NotificationResult:
        """Send through ``wecom_notify`` and persist one log row per target."""

        message = TextCardMessage(
            title=payload['title'],
            description=payload['description'],
            url=payload['url'],
            btntxt=self.settings.notifications.button_text,
        )
        try:
            results = self._get_wecom_client().send(profile, message)
        except Exception as exc:  # pragma: no cover
            response_payload = {'error': str(exc)}
            self._write_log(session, biz_type, biz_id, 'wecom', 'textcard', 'FAILED', payload, response_payload)
            return NotificationResult(status='FAILED', response_payload=response_payload)

        if not results:
            response_payload = {'error': 'no wecom targets configured'}
            self._write_log(session, biz_type, biz_id, 'wecom', 'textcard', 'FAILED', payload, response_payload)
            return NotificationResult(status='FAILED', response_payload=response_payload)

        aggregate_status = 'SENT'
        aggregate_response: dict = {'results': []}
        for item in results:
            self._write_log(
                session,
                biz_type,
                biz_id,
                item.target_label,
                item.message_type,
                item.status,
                item.request_payload,
                item.response_payload,
            )
            aggregate_response['results'].append(
                {
                    'status': item.status,
                    'target_kind': item.target_kind,
                    'target_label': item.target_label,
                    'response_payload': item.response_payload,
                }
            )
            if item.status != 'SENT':
                aggregate_status = 'FAILED'
        return NotificationResult(status=aggregate_status, response_payload=aggregate_response)

    def _write_log(
        self,
        session: Session,
        biz_type: str,
        biz_id: int,
        receiver_string: str,
        message_type: str,
        status_value: str,
        request_payload: dict,
        response_payload: dict,
    ) -> None:
        """Persist one outbound notification attempt for later troubleshooting."""

        session.add(
            NotificationLog(
                biz_type=biz_type,
                biz_id=biz_id,
                receiver=receiver_string,
                message_type=message_type,
                status=status_value,
                request_payload=request_payload,
                response_payload=response_payload,
            )
        )
