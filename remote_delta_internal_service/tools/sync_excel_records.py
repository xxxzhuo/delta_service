"""One-off Excel record sync for June 2026 repair history and work orders.

The script is intentionally standalone: it reads three operator-provided Excel
exports, updates the current Jiandaoyun snapshot, and optionally creates work
orders without enqueueing dispatch notifications.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time
from typing import Any

from openpyxl import load_workbook
from sqlalchemy import func, select, text

from app.core.config import get_settings
from app.core.timezone import beijing_now
from app.db.session import get_session_factory
from app.models.entities import (
    DecisionAuditRecord,
    EngineerIdentityMap,
    RepairRequest,
    RequestPlan,
    ReviewDecision,
    ScheduleAssignment,
    WorkOrder,
    WorkOrderEvent,
)
from app.services.schedule_windows import DEFAULT_SCHEDULE_WINDOW, build_scheduled_at
from delta_customer_request.reference_data.models import ReferenceDataSnapshot
from delta_customer_request.reference_data.sqlite_jiandaoyun import connect_reference_db, ensure_schema


PLACEHOLDER_PHONE = "00000000000"
REQUEST_ID_RE = re.compile(r"^KHFK\d+$")
WEEK_START = "2026-06-22"
WEEK_DATES = ["2026-06-22", "2026-06-23", "2026-06-24", "2026-06-25", "2026-06-26", "2026-06-27", "2026-06-28"]


def clean(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    return str(value).strip()


def boolish(value: Any) -> bool:
    text = clean(value).lower()
    return text in {"是", "true", "1", "yes", "y", "需要", "on"}


def numberish(value: Any, default: int = 0) -> int:
    text = clean(value)
    if not text:
        return default
    try:
        return int(float(text))
    except ValueError:
        return default


def dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def now_iso() -> str:
    return beijing_now().replace(microsecond=0).isoformat()


def row_values(ws, row_index: int) -> list[Any]:
    return [ws.cell(row_index, col).value for col in range(1, ws.max_column + 1)]


def raw_row_dict(ws, row_index: int) -> dict[str, Any]:
    headers_1 = row_values(ws, 1)
    headers_2 = row_values(ws, 2) if ws.max_row >= 2 else [None] * ws.max_column
    values = row_values(ws, row_index)
    output: dict[str, Any] = {}
    current_group = ""
    for index, value in enumerate(values):
        top = clean(headers_1[index])
        sub = clean(headers_2[index])
        if top:
            current_group = top
        key = top or sub or f"column_{index + 1}"
        if sub and top:
            key = f"{top}.{sub}"
        elif sub and current_group:
            key = f"{current_group}.{sub}"
        output[key] = clean(value)
    return output


def load_history_comparison(path: Path) -> list[dict[str, Any]]:
    ws = load_workbook(path, data_only=True).active
    cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row_index in range(3, ws.max_row + 1):
        request_id = clean(ws.cell(row_index, 1).value)
        if not REQUEST_ID_RE.match(request_id):
            continue
        if request_id in seen:
            raise ValueError(f"duplicate history request id: {request_id}")
        seen.add(request_id)
        spares: dict[str, dict[str, Any]] = {}
        spare_code = clean(ws.cell(row_index, 16).value)
        spare_name = clean(ws.cell(row_index, 17).value)
        if spare_code or spare_name:
            spares[spare_name or spare_code] = {"code": spare_code, "quantity": 1}
        actual_plan = clean(ws.cell(row_index, 20).value)
        case = {
            "request_id": request_id,
            "submission_type": clean(ws.cell(row_index, 2).value) or None,
            "car_id": clean(ws.cell(row_index, 3).value),
            "mine_name": clean(ws.cell(row_index, 4).value) or None,
            "entity_id": None,
            "car_type": clean(ws.cell(row_index, 5).value) or None,
            "current_miles": numberish(ws.cell(row_index, 9).value),
            "service_suspension": boolish(ws.cell(row_index, 10).value),
            "safety_issue": False,
            "description": clean(ws.cell(row_index, 11).value),
            "reporter": clean(ws.cell(row_index, 13).value) or None,
            "request_date": clean(ws.cell(row_index, 14).value),
            "importance_label": None,
            "issue_type": None,
            "fault_type": None,
            "repair_plan": actual_plan or None,
            "senior_required": bool(clean(ws.cell(row_index, 12).value)),
            "research_required": False,
            "maintenance_members": [name for name in re.split(r"[、，,;\s]+", clean(ws.cell(row_index, 12).value)) if name],
            "spares": spares,
            "sync_audit": {
                "source": "weekly_history_comparison_20260620",
                "actual_plan": actual_plan,
                "knowledge_base_options": [
                    {"plan": clean(ws.cell(row_index, 20).value), "cost": clean(ws.cell(row_index, 21).value)},
                    {"plan": clean(ws.cell(row_index, 22).value), "cost": clean(ws.cell(row_index, 23).value)},
                    {"plan": clean(ws.cell(row_index, 24).value), "cost": clean(ws.cell(row_index, 25).value)},
                ],
                "system_recommendation": clean(ws.cell(row_index, 26).value),
                "comparison_diff": clean(ws.cell(row_index, 27).value),
                "raw_row": raw_row_dict(ws, row_index),
            },
        }
        cases.append(case)
    if len(cases) != 28:
        raise ValueError(f"expected 28 history rows, got {len(cases)}")
    return cases


def load_pending_tasks(path: Path) -> list[dict[str, Any]]:
    ws = load_workbook(path, data_only=True).active
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row_index in range(3, ws.max_row + 1):
        request_id = clean(ws.cell(row_index, 2).value)
        if not REQUEST_ID_RE.match(request_id):
            continue
        if request_id in seen:
            raise ValueError(f"duplicate pending request id: {request_id}")
        seen.add(request_id)
        task = {
            "request_id": request_id,
            "request_date": clean(ws.cell(row_index, 3).value) or "2026-06-23",
            "submission_type": clean(ws.cell(row_index, 4).value),
            "vehicle_plate": clean(ws.cell(row_index, 5).value),
            "mine_name": clean(ws.cell(row_index, 6).value) or clean(ws.cell(row_index, 7).value),
            "customer_name": clean(ws.cell(row_index, 7).value) or clean(ws.cell(row_index, 6).value) or clean(ws.cell(row_index, 21).value) or "导入客户",
            "entity_id": clean(ws.cell(row_index, 8).value),
            "car_type": clean(ws.cell(row_index, 9).value),
            "current_miles": numberish(ws.cell(row_index, 13).value),
            "service_suspension": boolish(ws.cell(row_index, 14).value),
            "safety_issue": boolish(ws.cell(row_index, 17).value),
            "problem_desc": clean(ws.cell(row_index, 19).value),
            "current_engineer": clean(ws.cell(row_index, 20).value),
            "reporter_phone": clean(ws.cell(row_index, 21).value) or PLACEHOLDER_PHONE,
            "reporter": clean(ws.cell(row_index, 22).value) or clean(ws.cell(row_index, 24).value) or "导入用户",
            "reviewer": clean(ws.cell(row_index, 25).value) or "导入同步",
            "responsible": clean(ws.cell(row_index, 26).value),
            "needs_spares": boolish(ws.cell(row_index, 27).value),
            "direct_dispatch": boolish(ws.cell(row_index, 28).value),
            "dispatch_engineer": clean(ws.cell(row_index, 29).value) or clean(ws.cell(row_index, 20).value),
            "priority": clean(ws.cell(row_index, 30).value),
            "spare_pickup": clean(ws.cell(row_index, 31).value),
            "raw_row": raw_row_dict(ws, row_index),
        }
        tasks.append(task)
    if len(tasks) != 12:
        raise ValueError(f"expected 12 pending task rows, got {len(tasks)}")
    return tasks


def load_schedule(path: Path) -> dict[str, dict[str, Any]]:
    ws = load_workbook(path, data_only=True).active
    schedule: dict[str, dict[str, Any]] = {}
    for row_index in range(4, ws.max_row + 1):
        name = clean(ws.cell(row_index, 2).value)
        if not name:
            continue
        daily = []
        for offset, date_value in enumerate(WEEK_DATES, start=8):
            task = clean(ws.cell(row_index, offset).value)
            daily.append({"date": date_value, "task": task})
        first_open = next((item for item in daily if item["task"] in {"", "待定"}), None)
        previous = [item["task"] for item in daily if item["task"] and item["task"] != "待定"]
        schedule[name] = {
            "available_date": (first_open or daily[-1])["date"],
            "last_task": previous[-1] if previous else None,
            "week": clean(ws.cell(row_index, 6).value),
            "daily": daily,
        }
    if len(schedule) != 5:
        raise ValueError(f"expected 5 schedule rows, got {len(schedule)}")
    return schedule


def token_score(text: str, candidate: str) -> int:
    haystack = clean(candidate)
    score = 0
    for token in re.split(r"[\s,，、。；;（）()#]+", clean(text)):
        token = token.strip()
        if len(token) >= 2 and token in haystack:
            score += len(token)
    return score


def match_schedule(task: dict[str, Any], schedule: dict[str, dict[str, Any]]) -> dict[str, Any]:
    engineer = task["dispatch_engineer"]
    row = schedule.get(engineer)
    if not row:
        return {"date": task["request_date"][:10] or "2026-06-23", "matched": False, "reason": "engineer_schedule_missing", "task": ""}
    search_text = f"{task['mine_name']} {task['problem_desc']} {task['submission_type']}"
    best = None
    best_score = 0
    for item in row["daily"]:
        score = token_score(search_text, item["task"])
        if score > best_score:
            best = item
            best_score = score
    if best and best_score > 0:
        return {"date": best["date"], "matched": True, "reason": "weekly_schedule_text_match", "task": best["task"], "score": best_score}
    return {"date": task["request_date"][:10] or "2026-06-23", "matched": False, "reason": "fallback_request_date", "task": ""}


def app_counts(session) -> dict[str, int]:
    return {
        "repair_requests": session.scalar(select(func.count(RepairRequest.id))) or 0,
        "work_orders": session.scalar(select(func.count(WorkOrder.id))) or 0,
        "schedule_assignments": session.scalar(select(func.count(ScheduleAssignment.id))) or 0,
        "dispatch_outbox": session.execute(
            text("select count(*) from notification_outbox where biz_type='WORK_ORDER_DISPATCH'")
        ).scalar_one(),
    }


def resolve_engineer(session, name: str) -> tuple[str, str] | None:
    row = session.scalar(
        select(EngineerIdentityMap).where(
            EngineerIdentityMap.engineer_name == name,
            EngineerIdentityMap.active == 1,
        )
    )
    if row is None:
        return None
    userid = clean(row.wecom_userid)
    if not userid or userid.startswith("#") or userid.isdigit():
        return None
    return row.engineer_name, userid


def current_snapshot(conn: sqlite3.Connection) -> tuple[sqlite3.Row, dict[str, Any]]:
    row = conn.execute(
        """
        SELECT *
        FROM jdy_reference_snapshots
        WHERE is_current = 1
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        raise RuntimeError("no current reference snapshot")
    return row, json.loads(row["snapshot_json"])


def upsert_snapshot(db_path: Path, history_cases: list[dict[str, Any]], schedule: dict[str, dict[str, Any]], *, dry_run: bool) -> dict[str, Any]:
    conn = connect_reference_db(db_path)
    ensure_schema(conn)
    try:
        current_row, payload = current_snapshot(conn)
        before_counts = dict(payload.get("row_counts") or {})
        existing_cases = list(payload.get("history_cases") or [])
        by_id = {clean(item.get("request_id")): dict(item) for item in existing_cases if clean(item.get("request_id"))}
        added = 0
        updated = 0
        for case in history_cases:
            if case["request_id"] in by_id:
                merged = {**by_id[case["request_id"]], **case}
                by_id[case["request_id"]] = merged
                updated += 1
            else:
                by_id[case["request_id"]] = case
                added += 1
        payload["history_cases"] = list(by_id.values())
        staff_schedule = dict(payload.get("staff_schedule") or {})
        schedule_updates = []
        for name, row in schedule.items():
            current = dict(staff_schedule.get(name) or {})
            current.update(
                {
                    "available_date": row["available_date"],
                    "last_task": row["last_task"],
                    "weekly_schedule": row["daily"],
                    "sync_source": "weekly_schedule_20260623",
                }
            )
            staff_schedule[name] = current
            schedule_updates.append(name)
        payload["staff_schedule"] = staff_schedule
        snapshot = ReferenceDataSnapshot.from_sources(
            sources={key: payload.get(key, {} if key != "history_cases" else []) for key in (
                "vehicles",
                "customers",
                "parts_catalog",
                "material_codes",
                "pricing",
                "inventory",
                "distance_matrix",
                "senior_skills",
                "staff_schedule",
                "history_cases",
            )},
            snapshot_id=f"excel_sync:{int(time.time())}:{payload.get('snapshot_id', current_row['snapshot_id'])}",
            source="excel_sync",
            engineer_userids=payload.get("engineer_userids") or {},
            validation_warnings=list(payload.get("validation_warnings") or []),
        )
        new_payload = asdict(snapshot)
        after_counts = dict(snapshot.row_counts)
        result = {
            "db_path": str(db_path),
            "current_snapshot_id": current_row["snapshot_id"],
            "new_snapshot_id": snapshot.snapshot_id,
            "history_added": added,
            "history_updated": updated,
            "schedule_updates": schedule_updates,
            "row_counts_before": before_counts,
            "row_counts_after": after_counts,
        }
        if dry_run:
            return result
        now = now_iso()
        with conn:
            run = conn.execute(
                """
                INSERT INTO jdy_sync_runs
                    (status, started_at, finished_at, duration_seconds, app_id, forms_json,
                     row_counts_json, validation_warnings_json, snapshot_id, error_message, schema_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "success",
                    now,
                    now,
                    0.0,
                    "excel_sync",
                    dump_json({"history_comparison": 28, "staff_schedule": 5}),
                    dump_json(after_counts),
                    dump_json(snapshot.validation_warnings),
                    snapshot.snapshot_id,
                    "",
                    "excel-sync.v1",
                ),
            )
            run_id = int(run.lastrowid)
            conn.execute("UPDATE jdy_reference_snapshots SET is_current = 0 WHERE is_current = 1")
            conn.execute(
                """
                INSERT INTO jdy_reference_snapshots
                    (run_id, snapshot_id, source, fetched_at, row_counts_json,
                     validation_warnings_json, snapshot_json, is_current, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    run_id,
                    snapshot.snapshot_id,
                    snapshot.source,
                    snapshot.fetched_at,
                    dump_json(after_counts),
                    dump_json(snapshot.validation_warnings),
                    dump_json(new_payload),
                    now,
                ),
            )
        return result
    finally:
        conn.close()


def create_work_orders(tasks: list[dict[str, Any]], schedule: dict[str, dict[str, Any]], *, dry_run: bool) -> dict[str, Any]:
    SessionLocal = get_session_factory()
    created = []
    skipped = []
    failed = []
    schedule_matches = []
    with SessionLocal() as session:
        before = app_counts(session)
        for task in tasks:
            existing = session.scalar(select(RepairRequest).where(RepairRequest.request_no == task["request_id"]))
            if existing is not None:
                skipped.append({"request_id": task["request_id"], "reason": "repair_request_exists", "db_id": existing.id})
                continue
            identity = resolve_engineer(session, task["dispatch_engineer"])
            if identity is None:
                failed.append({"request_id": task["request_id"], "reason": "engineer_identity_unresolved", "engineer": task["dispatch_engineer"]})
                continue
            engineer_name, engineer_userid = identity
            match = match_schedule(task, schedule)
            scheduled_at = build_scheduled_at(match["date"], DEFAULT_SCHEDULE_WINDOW)
            schedule_matches.append({"request_id": task["request_id"], "engineer": engineer_name, "scheduled_at": scheduled_at, **match})
            final_plan = {
                "plan_code": "IMPORT",
                "title": f"导入工单：{task['submission_type'] or task['priority'] or '维修任务'}",
                "summary": task["problem_desc"],
                "engineer_name": engineer_name,
                "engineer_wecom_userid": engineer_userid,
                "scheduled_at": scheduled_at,
                "task_content": task["problem_desc"],
                "sync_source": "pending_tasks_20260623164649",
                "source_request_id": task["request_id"],
                "source_raw_row": task["raw_row"],
                "schedule_match": match,
            }
            if dry_run:
                created.append({"request_id": task["request_id"], "would_create": True, "engineer": engineer_name, "scheduled_at": scheduled_at})
                continue
            repair_request = RepairRequest(
                request_no=task["request_id"],
                customer_name=task["customer_name"],
                customer_phone=task["reporter_phone"] or PLACEHOLDER_PHONE,
                vehicle_plate=task["vehicle_plate"],
                location=task["mine_name"] or task["customer_name"],
                problem_type=task["submission_type"] or task["priority"] or "售后维修",
                problem_desc=task["problem_desc"],
                service_suspension=1 if task["service_suspension"] else 0,
                attachments_json=[],
                wechat_openid="",
                status="COMPLETED",
                selected_plan_code="IMPORT",
                final_plan_json=final_plan,
            )
            session.add(repair_request)
            session.flush()
            plan = RequestPlan(
                request_id=repair_request.id,
                plan_code="IMPORT",
                title=final_plan["title"],
                summary=final_plan["summary"],
                content_json=final_plan,
                is_base_for_final=1,
            )
            session.add(plan)
            session.flush()
            decision = ReviewDecision(
                request_id=repair_request.id,
                decision_type="CUSTOM",
                base_plan_code="IMPORT",
                final_plan_json=final_plan,
                reviewer_user_id="excel_sync",
                reviewer_name=task["reviewer"] or "Excel同步",
                comment="Excel记录同步导入，派工通知已抑制",
            )
            session.add(decision)
            session.flush()
            session.add(
                DecisionAuditRecord(
                    request_id=repair_request.id,
                    review_decision_id=decision.id,
                    base_plan_code="IMPORT",
                    decision_type="CUSTOM",
                    ai_original_plan_json=final_plan,
                    human_final_plan_json=final_plan,
                    changed_fields_json={},
                    reviewer_user_id="excel_sync",
                    reviewer_name=decision.reviewer_name,
                )
            )
            work_order = WorkOrder(
                work_order_no=f"WO{task['request_id']}",
                request_id=repair_request.id,
                status="DISPATCHED",
                engineer_name=engineer_name,
                engineer_wecom_userid=engineer_userid,
                scheduled_at=scheduled_at,
                task_content=task["problem_desc"],
                final_plan_snapshot_json=final_plan,
                dispatch_count=1,
            )
            session.add(work_order)
            session.flush()
            session.add(
                ScheduleAssignment(
                    work_order_id=work_order.id,
                    engineer_userid=engineer_userid,
                    engineer_name=engineer_name,
                    scheduled_date=match["date"],
                    schedule_window=DEFAULT_SCHEDULE_WINDOW,
                    status="DISPATCHED",
                )
            )
            session.add(
                WorkOrderEvent(
                    work_order_id=work_order.id,
                    event_type="CREATED",
                    before_json=None,
                    after_json={
                        "engineer_name": engineer_name,
                        "engineer_wecom_userid": engineer_userid,
                        "scheduled_at": scheduled_at,
                        "task_content": task["problem_desc"],
                        "sync_source": "pending_tasks_20260623164649",
                    },
                    operator_name="excel_sync",
                    remark="Excel记录同步导入，未触发派工通知",
                )
            )
            created.append({"request_id": task["request_id"], "work_order_no": work_order.work_order_no, "engineer": engineer_name, "scheduled_at": scheduled_at})
        if dry_run:
            session.rollback()
            after = before
        else:
            session.commit()
            after = app_counts(session)
    return {
        "counts_before": before,
        "counts_after": after,
        "created": created,
        "skipped": skipped,
        "failed": failed,
        "schedule_matches": schedule_matches,
    }


def backup_file(path: Path, backup_dir: Path) -> str | None:
    if not path.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"{path.name}.{datetime.now().strftime('%Y%m%d-%H%M%S')}.bak"
    shutil.copy2(path, target)
    return str(target)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sync June 2026 repair Excel records into production data stores.")
    parser.add_argument("--history-comparison-xlsx", required=True)
    parser.add_argument("--pending-tasks-xlsx", required=True)
    parser.add_argument("--schedule-xlsx", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--suppress-dispatch-notifications", action="store_true")
    parser.add_argument("--report-path", default="")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.apply and not args.suppress_dispatch_notifications:
        raise SystemExit("--apply requires --suppress-dispatch-notifications for this sync")
    history_path = Path(args.history_comparison_xlsx)
    pending_path = Path(args.pending_tasks_xlsx)
    schedule_path = Path(args.schedule_xlsx)
    history_cases = load_history_comparison(history_path)
    pending_tasks = load_pending_tasks(pending_path)
    schedule = load_schedule(schedule_path)

    settings = get_settings()
    app_db = Path(settings.database.url.removeprefix("sqlite:///")) if settings.database.url.startswith("sqlite:///") else None
    jdy_db = Path(settings.jiandaoyun.local_db_path)
    snapshot_db = Path(settings.jiandaoyun.snapshot_db_path or settings.jiandaoyun.local_db_path)
    dry_run = bool(args.dry_run)
    backups: dict[str, str | None] = {}
    if args.apply:
        backup_dir = Path("/mnt/data/services/delta_internal_service/.local/backups/excel-sync-20260623")
        if app_db is not None:
            backups["app_db"] = backup_file(app_db, backup_dir)
        backups["jdy_db"] = backup_file(jdy_db, backup_dir)
        backups["snapshot_db"] = backup_file(snapshot_db, backup_dir)

    report = {
        "mode": "dry-run" if dry_run else "apply",
        "inputs": {
            "history_comparison_xlsx": str(history_path),
            "pending_tasks_xlsx": str(pending_path),
            "schedule_xlsx": str(schedule_path),
        },
        "parsed": {
            "history_cases": len(history_cases),
            "pending_tasks": len(pending_tasks),
            "schedule_engineers": len(schedule),
        },
        "backups": backups,
        "reference_sync": {
            "jdy_db": upsert_snapshot(jdy_db, history_cases, schedule, dry_run=dry_run),
            "snapshot_db": upsert_snapshot(snapshot_db, history_cases, schedule, dry_run=dry_run),
        },
        "work_order_sync": create_work_orders(pending_tasks, schedule, dry_run=dry_run),
    }
    report_path = Path(args.report_path) if args.report_path else Path.cwd() / f"excel-sync-report-{report['mode']}-{int(time.time())}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"report_path": str(report_path), **report["parsed"], "mode": report["mode"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
