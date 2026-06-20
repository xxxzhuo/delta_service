"""Notification delivery helpers for the repair request MVP.

Business flows build human-readable payloads and target profiles. Enterprise WeCom
delivery is delegated to the shared ``wecom_notify`` package; Server酱 and mock
providers stay in this module for local phone debugging.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from sqlalchemy.orm import Session
from wecom_notify import NotifyProfile, TextCardMessage, WeComCredentials, WeComNotifyClient

from app.core.config import Settings, WeComTargetSpecSettings
from app.models.entities import NotificationLog, RepairRequest, WorkOrder
from app.services.wecom_targets import (
    WeComTargetSpec,
    build_notify_profile,
    resolve_work_order_target_specs,
    target_spec_from_userids,
)


def _dispatcher_review_url(settings: Settings) -> str:
    """Return the dispatcher review URL with a forced role hint for deep links."""

    base = settings.server.ops_base_url.rstrip('/')
    fragment = settings.server.review_page_hash.lstrip('#') or 'reviews'
    return f'{base}/?expected_role=dispatcher#{fragment}'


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
            'url': _dispatcher_review_url(self.settings),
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
        """Route one notification through the configured provider and log it."""

        profile = build_notify_profile(target_specs)
        legacy_receivers = self._legacy_receiver_list(target_specs)
        receiver_string = ','.join(legacy_receivers) or str(len(profile.targets))
        provider = self.settings.notifications.provider
        if provider == 'mock':
            return self._log_mock(session, biz_type, biz_id, receiver_string, payload, legacy_receivers or [receiver_string])
        if provider == 'wecom':
            return self._send_wecom(session, biz_type, biz_id, profile, payload)
        if provider == 'serverchan':
            return self._send_serverchan(session, biz_type, biz_id, receiver_string, payload)
        response_payload = {'error': f'unsupported provider: {provider}'}
        self._write_log(session, biz_type, biz_id, receiver_string, 'notification', 'FAILED', payload, response_payload)
        return NotificationResult(status='FAILED', response_payload=response_payload)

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
                }
            )
            if item.status != 'SENT':
                aggregate_status = 'FAILED'
        return NotificationResult(status=aggregate_status, response_payload=aggregate_response)

    def _send_serverchan(
        self,
        session: Session,
        biz_type: str,
        biz_id: int,
        receiver_string: str,
        payload: dict,
    ) -> NotificationResult:
        """Send one personal WeChat debug notification through Server酱."""

        if not self.settings.serverchan.send_key:
            response_payload = {'error': 'serverchan.send_key 未配置'}
            self._write_log(session, biz_type, biz_id, receiver_string, 'serverchan', 'FAILED', payload, response_payload)
            return NotificationResult(status='FAILED', response_payload=response_payload)

        title = f"{self.settings.serverchan.title_prefix} {payload['title']}".strip()
        body = (
            f"{payload['description']}\n\n"
            f"[{self.settings.notifications.button_text}]({payload['url']})"
        )
        request_payload = {
            'title': title,
            'desp': body,
        }
        if self.settings.serverchan.channel:
            request_payload['channel'] = self.settings.serverchan.channel
        if self.settings.serverchan.openid:
            request_payload['openid'] = self.settings.serverchan.openid

        try:
            with httpx.Client(timeout=10.0) as client:
                response = client.post(
                    f"https://sctapi.ftqq.com/{self.settings.serverchan.send_key}.send",
                    data=request_payload,
                )
                response.raise_for_status()
                response_json = response.json()
            status_value = 'SENT' if response_json.get('code') == 0 else 'FAILED'
            self._write_log(session, biz_type, biz_id, receiver_string or 'serverchan', 'serverchan', status_value, request_payload, response_json)
            return NotificationResult(status=status_value, response_payload=response_json)
        except Exception as exc:  # pragma: no cover - network failures are environment dependent.
            response_payload = {'error': str(exc)}
            self._write_log(session, biz_type, biz_id, receiver_string or 'serverchan', 'serverchan', 'FAILED', request_payload, response_payload)
            return NotificationResult(status='FAILED', response_payload=response_payload)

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
