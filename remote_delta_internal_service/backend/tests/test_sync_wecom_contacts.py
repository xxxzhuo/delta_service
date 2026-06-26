from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import Base
from app.models.entities import EngineerIdentityMap, RepairRequest, ScheduleAssignment, WorkOrder
from tools import sync_wecom_contacts
from tools.sync_wecom_contacts import (
    WeComContactError,
    WeComMember,
    build_staff_snapshot_patch,
    apply_sync_plan,
    build_sync_plan,
    error_report,
    is_deliverable_wecom_userid,
    load_local_engineers,
    run_sync,
)


def _session() -> Session:
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)()


def _seed_dispatch_rows(session: Session, *, name: str = "Li Si", userid: str = "13800138000") -> None:
    session.add(
        EngineerIdentityMap(
            engineer_id=name,
            engineer_name=name,
            wecom_userid=userid,
            source="jiandaoyun",
            active=1,
        )
    )
    request = RepairRequest(
        request_no="REQTEST",
        customer_name="Customer A",
        customer_phone="13900000000",
        location="Site A",
        problem_type="Electrical",
        problem_desc="Cannot start",
        status="COMPLETED",
    )
    session.add(request)
    session.flush()
    work_order = WorkOrder(
        work_order_no="WOTEST",
        request_id=request.id,
        status="DISPATCHED",
        engineer_name=name,
        engineer_wecom_userid=userid,
        scheduled_at="2026-06-24 上午",
        task_content="Check wiring",
        final_plan_snapshot_json={},
    )
    session.add(work_order)
    session.flush()
    session.add(
        ScheduleAssignment(
            work_order_id=work_order.id,
            engineer_userid=userid,
            engineer_name=name,
            scheduled_date="2026-06-24",
            schedule_window="上午",
            status="DISPATCHED",
        )
    )
    session.commit()


def test_build_sync_plan_matches_by_name_and_phone_without_writing() -> None:
    session = _session()
    _seed_dispatch_rows(session)

    members = [WeComMember(userid="lisi-wecom", name="Li Si", mobile="13800138000", department=(1,))]
    plan = build_sync_plan(load_local_engineers(session), members, ["name", "phone"])

    assert plan["conflicts"] == []
    assert plan["unmatched"] == []
    assert plan["planned_updates"] == [
        {
            "engineer_name": "Li Si",
            "current_userids": ["13800138000"],
            "target_userid": "lisi-wecom",
            "matched_by": "name",
            "wecom_member": {
                "userid": "lisi-wecom",
                "name": "Li Si",
                "mobile_suffix": "8000",
                "department": [1],
                "department_names": [],
                "position": "",
                "staff_role": "",
            },
        }
    ]

    row = session.scalars(select(EngineerIdentityMap)).one()
    assert row.wecom_userid == "13800138000"


def test_apply_sync_plan_updates_identity_work_order_and_schedule() -> None:
    session = _session()
    _seed_dispatch_rows(session)
    plan = {
        "planned_updates": [
            {
                "engineer_name": "Li Si",
                "target_userid": "lisi-wecom",
                "current_userids": ["13800138000"],
            }
        ]
    }

    counts = apply_sync_plan(session, plan)
    session.commit()

    identity = session.scalars(select(EngineerIdentityMap)).one()
    work_order = session.scalars(select(WorkOrder)).one()
    assignment = session.scalars(select(ScheduleAssignment)).one()
    assert counts == {"engineer_identity_map": 1, "work_orders": 1, "schedule_assignments": 1}
    assert identity.wecom_userid == "lisi-wecom"
    assert work_order.engineer_wecom_userid == "lisi-wecom"
    assert assignment.engineer_userid == "lisi-wecom"


def test_apply_sync_plan_accepts_phone_like_userid_returned_by_wecom() -> None:
    session = _session()
    _seed_dispatch_rows(session)
    plan = {
        "planned_updates": [
            {
                "engineer_name": "Li Si",
                "target_userid": "13723418463",
                "current_userids": ["13800138000"],
            }
        ]
    }

    counts = apply_sync_plan(session, plan)
    session.commit()

    assert counts["engineer_identity_map"] == 1
    assert session.scalars(select(EngineerIdentityMap)).one().wecom_userid == "13723418463"


def test_conflict_when_multiple_wecom_members_match_same_name() -> None:
    local = [sync_wecom_contacts.LocalEngineer(name="Li Si", current_userids={"13800138000"}, phones={"13800138000"})]
    members = [
        WeComMember(userid="lisi-a", name="Li Si", mobile="13800138000"),
        WeComMember(userid="lisi-b", name="Li Si", mobile="13900139000"),
    ]

    plan = build_sync_plan(local, members, ["name", "phone"])

    assert plan["planned_updates"] == []
    assert plan["unmatched"] == []
    assert plan["conflicts"][0]["reason"] == "multiple matching WeCom members"


def test_plan_backfills_stale_phone_when_real_userid_already_exists() -> None:
    local = [
        sync_wecom_contacts.LocalEngineer(
            name="Li Si",
            current_userids={"lisi-wecom", "13800138000"},
            phones={"13800138000"},
        )
    ]
    members = [WeComMember(userid="lisi-wecom", name="Li Si", mobile="13800138000")]

    plan = build_sync_plan(local, members, ["name", "phone"])

    assert plan["conflicts"] == []
    assert plan["planned_updates"][0]["target_userid"] == "lisi-wecom"


def test_conflict_when_target_userid_belongs_to_another_local_engineer() -> None:
    local = [
        sync_wecom_contacts.LocalEngineer(name="Li Si", current_userids={"13800138000"}, phones={"13800138000"}),
        sync_wecom_contacts.LocalEngineer(name="Wang Wu", current_userids={"lisi-wecom"}, phones=set()),
    ]
    members = [WeComMember(userid="lisi-wecom", name="Li Si", mobile="13800138000")]

    plan = build_sync_plan(local, members, ["name", "phone"])

    assert plan["planned_updates"] == []
    assert plan["conflicts"][0]["reason"] == "target userid already belongs to another local engineer"
    assert plan["conflicts"][0]["existing_owners"] == ["Wang Wu"]


def test_60011_error_report_is_actionable_and_empty() -> None:
    report = error_report(WeComContactError(60011, "no privilege to access/modify contact/party/agent", "user/list"))

    assert report["status"] == "FAILED"
    assert report["errcode"] == 60011
    assert "应用可见范围" in report["hint"]
    assert report["planned_updates"] == []


def test_phone_and_admin_are_not_deliverable_wecom_userids() -> None:
    assert not is_deliverable_wecom_userid("13800138000")
    assert not is_deliverable_wecom_userid("#admin")
    assert not is_deliverable_wecom_userid("")
    assert is_deliverable_wecom_userid("lisi-wecom")


def test_staff_snapshot_patch_uses_wecom_as_senior_source_of_truth() -> None:
    snapshot = {
        "customers": {
            "客户A": {"customer_name": "客户A", "senior_maintenance": "旧大工", "junior_maintenance": "旧中工"},
            "客户B": {"customer_name": "客户B", "senior_maintenance": "新大工", "junior_maintenance": "新中工"},
        },
        "senior_skills": {"旧大工": {"机械": True}, "新大工": {"机械": False, "电气": False}},
        "staff_schedule": {"新大工": {"available_date": "2026-06-25", "last_task": "客户B"}},
        "engineer_userids": {"旧大工": "old-senior"},
    }
    members = [
        WeComMember(userid="senior-new", name="新大工", staff_role="senior"),
        WeComMember(userid="junior-new", name="新中工", staff_role="junior"),
    ]

    patch = build_staff_snapshot_patch(snapshot, members)
    updates = patch["snapshot_updates"]

    assert set(updates["senior_skills"]) == {"新大工"}
    assert all(updates["senior_skills"]["新大工"].values())
    assert updates["staff_schedule"]["新大工"]["wecom_userid"] == "senior-new"
    assert updates["engineer_userids"]["新大工"] == "senior-new"
    assert updates["engineer_userids"]["新中工"] == "junior-new"
    assert updates["customers"]["客户A"]["senior_maintenance"] is None
    assert updates["customers"]["客户A"]["junior_maintenance"] is None
    assert updates["customers"]["客户B"]["senior_maintenance"] == "新大工"
    assert patch["senior_removed"] == ["旧大工"]


def test_run_sync_apply_flag_controls_database_writes(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "repair.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with SessionLocal() as session:
        _seed_dispatch_rows(session)
    engine.dispose()

    raw_config = {
        "wecom": {"corp_id": "corp", "agent_secret": "secret"},
        "database": {"url": f"sqlite:///{db_path.as_posix()}", "echo_sql": False},
    }
    monkeypatch.setattr(sync_wecom_contacts, "load_config", lambda _config_path=None: raw_config)
    fake_client = SimpleNamespace(
        all_members=lambda: ([WeComMember(userid="lisi-wecom", name="Li Si", mobile="13800138000")], [1])
    )

    dry_report = run_sync(apply=False, client=fake_client, sync_staff_snapshot=False)
    with SessionLocal() as session:
        assert session.scalars(select(EngineerIdentityMap)).one().wecom_userid == "13800138000"
    assert dry_report["mode"] == "dry-run"
    assert dry_report["planned_update_count"] == 1

    apply_report = run_sync(apply=True, client=fake_client, sync_staff_snapshot=False)
    with SessionLocal() as session:
        assert session.scalars(select(EngineerIdentityMap)).one().wecom_userid == "lisi-wecom"
        assert session.scalars(select(WorkOrder)).one().engineer_wecom_userid == "lisi-wecom"
        assert session.scalars(select(ScheduleAssignment)).one().engineer_userid == "lisi-wecom"
    assert apply_report["mode"] == "apply"
    assert apply_report["applied_counts"]["engineer_identity_map"] == 1
