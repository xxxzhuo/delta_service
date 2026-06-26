from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import Base
from app.models.entities import EngineerIdentityMap, RepairRequest, ScheduleAssignment, WorkOrder, WorkOrderEvent
from app.services import engineer_identity
from app.services.engineer_identity import backfill_engineer_assignments, identities_from_pairs, resolve_engineer_identity, sync_engineer_identity_map


def _fake_snapshot_identities(_settings):
    return identities_from_pairs([('Li Si', 'lisi-wecom'), ('Wang Wu', 'wangwu-wecom')])


def _session() -> Session:
    engine = create_engine('sqlite:///:memory:', future=True)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)()


def test_sync_engineer_identity_map_upserts_snapshot_rows(monkeypatch) -> None:
    monkeypatch.setattr(engineer_identity, '_snapshot_identities', _fake_snapshot_identities)
    session = _session()

    changed = sync_engineer_identity_map(session, SimpleNamespace())
    session.commit()

    rows = session.scalars(select(EngineerIdentityMap).order_by(EngineerIdentityMap.engineer_name.asc())).all()
    assert changed == 2
    assert [(row.engineer_name, row.wecom_userid, row.active) for row in rows] == [
        ('Li Si', 'lisi-wecom', 1),
        ('Wang Wu', 'wangwu-wecom', 1),
    ]
    assert resolve_engineer_identity(session, SimpleNamespace(), engineer_name='Li Si').wecom_userid == 'lisi-wecom'


def test_backfill_engineer_assignments_updates_work_order_and_schedule(monkeypatch) -> None:
    monkeypatch.setattr(engineer_identity, '_snapshot_identities', _fake_snapshot_identities)
    session = _session()
    request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status='COMPLETED',
    )
    session.add(request)
    session.flush()
    work_order = WorkOrder(
        work_order_no='WOTEST',
        request_id=request.id,
        status='DISPATCHED',
        engineer_name='Li Si',
        engineer_wecom_userid='',
        scheduled_at='2026-06-23 上午',
        task_content='Check wiring',
        final_plan_snapshot_json={},
    )
    session.add(work_order)
    session.flush()
    session.add(
        ScheduleAssignment(
            work_order_id=work_order.id,
            engineer_userid='',
            engineer_name='Li Si',
            scheduled_date='2026-06-23',
            schedule_window='上午',
            status='DISPATCHED',
        )
    )
    session.commit()

    changed = backfill_engineer_assignments(session, SimpleNamespace())
    session.commit()

    session.refresh(work_order)
    assignment = session.scalars(select(ScheduleAssignment).where(ScheduleAssignment.work_order_id == work_order.id)).one()
    assert changed == 2
    assert work_order.engineer_wecom_userid == 'lisi-wecom'
    assert assignment.engineer_userid == 'lisi-wecom'


def test_backfill_deletes_placeholder_dispatched_work_order(monkeypatch) -> None:
    monkeypatch.setattr(engineer_identity, '_snapshot_identities', _fake_snapshot_identities)
    session = _session()
    request = RepairRequest(
        request_no='REQTEST',
        customer_name='Customer A',
        customer_phone='13800000000',
        location='Site A',
        problem_type='Electrical',
        problem_desc='Cannot start',
        status='COMPLETED',
    )
    session.add(request)
    session.flush()
    work_order = WorkOrder(
        work_order_no='WOTEST',
        request_id=request.id,
        status='DISPATCHED',
        engineer_name='待分配',
        engineer_wecom_userid='',
        scheduled_at='2026-06-23 上午',
        task_content='Check wiring',
        final_plan_snapshot_json={},
    )
    session.add(work_order)
    session.flush()
    session.add(
        ScheduleAssignment(
            work_order_id=work_order.id,
            engineer_userid='',
            engineer_name='待分配',
            scheduled_date='2026-06-23',
            schedule_window='上午',
            status='DISPATCHED',
        )
    )
    session.commit()

    changed = backfill_engineer_assignments(session, SimpleNamespace())
    session.commit()

    assert changed == 1
    assert session.get(WorkOrder, work_order.id) is None
    assert session.scalars(select(ScheduleAssignment).where(ScheduleAssignment.work_order_id == work_order.id)).all() == []
    assert session.scalars(select(WorkOrderEvent).where(WorkOrderEvent.work_order_id == work_order.id)).all() == []
    session.refresh(request)
    assert request.status == 'PENDING_REVIEW'
    assert request.selected_plan_code is None
