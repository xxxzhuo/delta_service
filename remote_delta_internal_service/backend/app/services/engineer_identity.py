"""Canonical engineer identity mapping for dispatch and login."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from sqlalchemy import delete, null, select, update
from sqlalchemy.orm import Session

from app.core.timezone import beijing_now
from app.db.session import get_session_factory
from app.models.entities import EngineerIdentityMap, NotificationLog, NotificationOutbox, RepairRequest, ScheduleAdjustmentRequest, ScheduleAssignment, WorkOrder, WorkOrderEvent


@dataclass(frozen=True)
class EngineerIdentity:
    engineer_id: str
    name: str
    wecom_userid: str
    active: bool = True


def _clean(value: object) -> str:
    return str(value or '').strip()


def _engineer_id(name: str, wecom_userid: str) -> str:
    return _clean(wecom_userid) or _clean(name)


def _snapshot_identities(settings) -> list[EngineerIdentity]:
    from app.services.delta_reference_data import DeltaReferenceDataService

    snapshot = DeltaReferenceDataService(settings).current_snapshot()
    identities: list[EngineerIdentity] = []
    for name, userid in sorted((snapshot.engineer_userids or {}).items()):
        clean_name = _clean(name)
        clean_userid = _clean(userid)
        if clean_name and clean_userid:
            identities.append(
                EngineerIdentity(
                    engineer_id=_engineer_id(clean_name, clean_userid),
                    name=clean_name,
                    wecom_userid=clean_userid,
                )
            )
    return identities


def sync_engineer_identity_map(session: Session, settings) -> int:
    """Upsert engineer mappings from the current reference-data snapshot."""

    try:
        identities = _snapshot_identities(settings)
    except Exception:
        return 0
    now = beijing_now()
    changed = 0
    seen_userids: set[str] = set()
    for identity in identities:
        seen_userids.add(identity.wecom_userid)
        row = session.scalar(select(EngineerIdentityMap).where(EngineerIdentityMap.wecom_userid == identity.wecom_userid))
        if row is None:
            session.add(
                EngineerIdentityMap(
                    engineer_id=identity.engineer_id,
                    engineer_name=identity.name,
                    wecom_userid=identity.wecom_userid,
                    source='jiandaoyun',
                    active=1,
                    last_seen_at=now,
                )
            )
            changed += 1
            continue
        before = (row.engineer_id, row.engineer_name, row.active)
        row.engineer_id = identity.engineer_id
        row.engineer_name = identity.name
        row.source = 'jiandaoyun'
        row.active = 1
        row.last_seen_at = now
        if before != (row.engineer_id, row.engineer_name, row.active):
            changed += 1

    rows = session.scalars(select(EngineerIdentityMap).where(EngineerIdentityMap.source == 'jiandaoyun')).all()
    for row in rows:
        if row.wecom_userid not in seen_userids and row.active:
            row.active = 0
            changed += 1
    if changed:
        session.flush()
    return changed


def backfill_engineer_assignments(session: Session, settings) -> int:
    """Fill missing engineer userids on existing work orders and schedule rows."""

    sync_engineer_identity_map(session, settings)
    changed = 0
    work_orders = session.scalars(select(WorkOrder)).all()
    for work_order in work_orders:
        identity = resolve_engineer_identity(
            session,
            settings,
            engineer_name=work_order.engineer_name,
            wecom_userid=work_order.engineer_wecom_userid,
            sync_snapshot=False,
        )
        if not identity:
            if _delete_placeholder_dispatch(session, work_order):
                changed += 1
            continue
        if work_order.engineer_wecom_userid != identity.wecom_userid or work_order.engineer_name != identity.name:
            work_order.engineer_wecom_userid = identity.wecom_userid
            work_order.engineer_name = identity.name
            changed += 1
        assignment = session.scalar(select(ScheduleAssignment).where(ScheduleAssignment.work_order_id == work_order.id))
        if assignment and (assignment.engineer_userid != identity.wecom_userid or assignment.engineer_name != identity.name):
            assignment.engineer_userid = identity.wecom_userid
            assignment.engineer_name = identity.name
            changed += 1
    if changed:
        session.flush()
    return changed


def _delete_placeholder_dispatch(session: Session, work_order: WorkOrder) -> bool:
    """Delete historical placeholder dispatches that cannot reach an engineer."""

    if work_order.status != 'DISPATCHED':
        return False
    if _clean(work_order.engineer_wecom_userid):
        return False
    if _clean(work_order.engineer_name) not in {'待分配', '未指定工程师'}:
        return False

    request_id = work_order.request_id
    work_order_id = work_order.id
    session.execute(delete(ScheduleAdjustmentRequest).where(ScheduleAdjustmentRequest.work_order_id == work_order_id))
    session.execute(delete(ScheduleAssignment).where(ScheduleAssignment.work_order_id == work_order_id))
    session.execute(delete(WorkOrderEvent).where(WorkOrderEvent.work_order_id == work_order_id))
    session.execute(
        delete(NotificationOutbox).where(
            NotificationOutbox.biz_id == work_order_id,
            NotificationOutbox.biz_type.in_(['WORK_ORDER_DISPATCH', 'WORK_ORDER_CANCELLED', 'WORK_ORDER_SCHEDULE_CHANGED']),
        )
    )
    session.execute(
        delete(NotificationLog).where(
            NotificationLog.biz_id == work_order_id,
            NotificationLog.biz_type.in_(['WORK_ORDER_DISPATCH', 'WORK_ORDER_CANCELLED', 'WORK_ORDER_SCHEDULE_CHANGED']),
        )
    )
    session.delete(work_order)
    session.flush()

    remaining = session.scalar(select(WorkOrder.id).where(WorkOrder.request_id == request_id).limit(1))
    if remaining is None:
        request_record = session.get(RepairRequest, request_id)
        if request_record is not None and request_record.status == 'COMPLETED':
            session.execute(
                update(RepairRequest)
                .where(RepairRequest.id == request_id)
                .values(status='PENDING_REVIEW', selected_plan_code=None, final_plan_json=null())
            )
    return True


def resolve_engineer_identity(
    session: Session,
    settings,
    *,
    engineer_name: str = '',
    wecom_userid: str = '',
    sync_snapshot: bool = True,
) -> EngineerIdentity | None:
    """Resolve an engineer by userid first, then display name."""

    if sync_snapshot:
        sync_engineer_identity_map(session, settings)
    clean_userid = _clean(wecom_userid)
    clean_name = _clean(engineer_name)
    row = None
    if clean_userid:
        row = session.scalar(
            select(EngineerIdentityMap).where(
                EngineerIdentityMap.wecom_userid == clean_userid,
                EngineerIdentityMap.active == 1,
            )
        )
    if row is None and clean_name:
        row = session.scalar(
            select(EngineerIdentityMap).where(
                EngineerIdentityMap.engineer_name == clean_name,
                EngineerIdentityMap.active == 1,
            )
        )
    if row is None:
        return None
    return EngineerIdentity(
        engineer_id=row.engineer_id,
        name=row.engineer_name,
        wecom_userid=row.wecom_userid,
        active=bool(row.active),
    )


def list_engineer_identities(session: Session, settings) -> list[EngineerIdentity]:
    sync_engineer_identity_map(session, settings)
    rows = session.scalars(
        select(EngineerIdentityMap)
        .where(EngineerIdentityMap.active == 1)
        .order_by(EngineerIdentityMap.engineer_name.asc(), EngineerIdentityMap.wecom_userid.asc())
    ).all()
    return [
        EngineerIdentity(
            engineer_id=row.engineer_id,
            name=row.engineer_name,
            wecom_userid=row.wecom_userid,
            active=bool(row.active),
        )
        for row in rows
    ]


def list_engineer_identities_from_db(settings) -> list[EngineerIdentity]:
    """Best-effort helper for login/runtime code paths that do not own a session."""

    try:
        with get_session_factory()() as session:
            identities = list_engineer_identities(session, settings)
            session.commit()
            return identities
    except Exception:
        return []


def identities_from_pairs(pairs: Iterable[tuple[str, str]]) -> list[EngineerIdentity]:
    """Small test/helper adapter for raw (name, userid) pairs."""

    return [
        EngineerIdentity(engineer_id=_engineer_id(name, userid), name=_clean(name), wecom_userid=_clean(userid))
        for name, userid in pairs
        if _clean(name) and _clean(userid)
    ]
