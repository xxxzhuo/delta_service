"""Audit and optionally sync Enterprise WeCom engineer userids.

The script is intentionally operational and conservative:

* dry-run is the default and only prints a JSON audit report;
* secrets are read from config/env but never emitted;
* ambiguous matches are reported as conflicts and are never applied;
* apply mode only updates identity/userid fields used for dispatch ownership.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys
from typing import Any, Iterable

import httpx
from sqlalchemy import create_engine, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker


ROOT_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config_loader import load_raw_config_dict  # noqa: E402
from app.models.entities import EngineerIdentityMap, ScheduleAssignment, WorkOrder  # noqa: E402


WECOM_API_BASE = "https://qyapi.weixin.qq.com/cgi-bin"
CONTACT_SECRET_ENV = "REPAIR_WECOM_CONTACT_SECRET"
PHONE_RE = re.compile(r"^\+?\d[\d\-\s]{5,}$")
ISSUE_TYPES = ("机械", "电气", "强电", "液压", "软件")


class WeComContactError(RuntimeError):
    """Raised when Enterprise WeCom contact APIs cannot be read."""

    def __init__(self, code: int, message: str, endpoint: str) -> None:
        self.code = code
        self.message = message
        self.endpoint = endpoint
        super().__init__(f"WeCom API failed endpoint={endpoint} errcode={code} errmsg={message}")


@dataclass(frozen=True)
class WeComMember:
    userid: str
    name: str
    mobile: str = ""
    department: tuple[int, ...] = ()
    department_names: tuple[str, ...] = ()
    position: str = ""
    staff_role: str = ""


@dataclass
class LocalEngineer:
    name: str
    current_userids: set[str]
    phones: set[str]


def clean(value: object) -> str:
    return str(value or "").strip()


def normalize_phone(value: object) -> str:
    text = clean(value)
    if not PHONE_RE.match(text):
        return ""
    digits = re.sub(r"\D", "", text)
    return digits if len(digits) >= 6 else ""


def is_deliverable_wecom_userid(value: object) -> bool:
    text = clean(value)
    return bool(text and not text.startswith("#") and not normalize_phone(text))


def is_valid_wecom_userid_from_contacts(value: object) -> bool:
    """Return whether a userid returned by WeCom itself is usable.

    Existing local rows may contain phone numbers that are not WeCom userids.
    Those remain non-deliverable through `is_deliverable_wecom_userid`. Values
    returned by WeCom contacts are authoritative, and some enterprises use
    phone-like userids.
    """

    text = clean(value)
    return bool(text and not text.startswith("#"))


def public_error_hint(code: int, message: str) -> str:
    if code == 60011:
        return (
            "企业微信通讯录读取失败：当前凭据无权访问通讯录。请检查应用可见范围、"
            "读取通讯录权限、可信 IP，或改用通讯录 secret。"
        )
    return f"企业微信通讯录读取失败：errcode={code} errmsg={message}"


class WeComContactClient:
    """Small HTTP client for the WeCom contact APIs used by this script."""

    def __init__(self, corp_id: str, secret: str, *, base_url: str = WECOM_API_BASE, timeout: float = 10.0) -> None:
        self.corp_id = corp_id
        self.secret = secret
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _get(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            response = client.get(f"{self.base_url}/{endpoint}", params=params)
            response.raise_for_status()
            payload = response.json()
        code = int(payload.get("errcode", 0))
        if code != 0:
            raise WeComContactError(code, clean(payload.get("errmsg")), endpoint)
        return payload

    def access_token(self) -> str:
        payload = self._get("gettoken", {"corpid": self.corp_id, "corpsecret": self.secret})
        return clean(payload.get("access_token"))

    def department_ids(self, access_token: str) -> list[int]:
        return sorted(self.department_map(access_token))

    def department_map(self, access_token: str) -> dict[int, str]:
        payload = self._get("department/list", {"access_token": access_token})
        departments = payload.get("department") or payload.get("department_id") or []
        mapping: dict[int, str] = {}
        for item in departments:
            if isinstance(item, dict):
                raw_id = item.get("id")
                name = clean(item.get("name"))
            else:
                raw_id = item
                name = ""
            try:
                mapping[int(raw_id)] = name
            except (TypeError, ValueError):
                continue
        if mapping:
            return mapping

        payload = self._get("department/simplelist", {"access_token": access_token})
        departments = payload.get("department_id") or []
        ids: list[int] = []
        for item in departments:
            raw_id = item.get("id") if isinstance(item, dict) else item
            try:
                ids.append(int(raw_id))
            except (TypeError, ValueError):
                continue
        return {department_id: "" for department_id in sorted(set(ids))}

    def members_for_department(self, access_token: str, department_id: int, department_names: dict[int, str]) -> list[WeComMember]:
        payload = self._get(
            "user/list",
            {"access_token": access_token, "department_id": department_id, "fetch_child": 0},
        )
        members: list[WeComMember] = []
        for row in payload.get("userlist") or []:
            userid = clean(row.get("userid"))
            name = clean(row.get("name"))
            if not userid or not name:
                continue
            departments = tuple(int(item) for item in (row.get("department") or []) if str(item).isdigit())
            names = tuple(department_names.get(item, "") for item in departments if department_names.get(item, ""))
            position = clean(row.get("position"))
            members.append(
                WeComMember(
                    userid=userid,
                    name=name,
                    mobile=normalize_phone(row.get("mobile")),
                    department=departments,
                    department_names=names,
                    position=position,
                    staff_role=classify_staff_role(name=name, position=position, department_names=names),
                )
            )
        return members

    def all_members(self) -> tuple[list[WeComMember], list[int]]:
        token = self.access_token()
        department_names = self.department_map(token)
        department_ids = sorted(department_names)
        if not department_ids:
            raise WeComContactError(0, "department list is empty", "department/list")
        by_userid: dict[str, WeComMember] = {}
        for department_id in department_ids:
            for member in self.members_for_department(token, department_id, department_names):
                by_userid.setdefault(member.userid, member)
        return sorted(by_userid.values(), key=lambda item: (item.name, item.userid)), department_ids


def classify_staff_role(*, name: str, position: str = "", department_names: Iterable[str] = ()) -> str:
    """Classify WeCom contacts into senior/junior technicians by visible labels."""

    labels = " ".join([clean(name), clean(position), *(clean(item) for item in department_names)]).lower()
    if "大工" in labels or "senior" in labels:
        return "senior"
    if "中工" in labels or "junior" in labels:
        return "junior"
    return ""


def load_config(config_path: str | None = None) -> dict[str, Any]:
    return load_raw_config_dict(Path(config_path) if config_path else None)


def wecom_credentials(raw_config: dict[str, Any]) -> tuple[str, str, str]:
    wecom = raw_config.get("wecom") or {}
    corp_id = clean(wecom.get("corp_id"))
    app_secret = clean(wecom.get("agent_secret"))
    contact_secret = clean(os.environ.get(CONTACT_SECRET_ENV))
    secret = contact_secret or app_secret
    source = CONTACT_SECRET_ENV if contact_secret else "wecom.agent_secret"
    if not corp_id or not secret:
        raise RuntimeError("缺少企业微信 corp_id 或 secret，请检查配置/env。")
    return corp_id, secret, source


def database_url(raw_config: dict[str, Any], db_path: str | None = None) -> str:
    if db_path:
        return f"sqlite:///{Path(db_path).resolve().as_posix()}"
    database = raw_config.get("database") or {}
    url = clean(database.get("url"))
    if not url:
        raise RuntimeError("缺少 database.url，无法连接数据库。")
    return url


def create_db_engine(raw_config: dict[str, Any], db_path: str | None = None) -> Engine:
    url = database_url(raw_config, db_path)
    connect_args = {"check_same_thread": False, "timeout": 30} if url.startswith("sqlite") else {}
    return create_engine(url, future=True, connect_args=connect_args)


def _bucket_add(buckets: dict[str, LocalEngineer], name: str, userid: str = "") -> None:
    clean_name = clean(name)
    if not clean_name:
        return
    bucket = buckets.setdefault(clean_name, LocalEngineer(name=clean_name, current_userids=set(), phones=set()))
    clean_userid = clean(userid)
    if clean_userid:
        bucket.current_userids.add(clean_userid)
    phone = normalize_phone(clean_userid)
    if phone:
        bucket.phones.add(phone)


def load_local_engineers(session: Session) -> list[LocalEngineer]:
    buckets: dict[str, LocalEngineer] = {}
    for row in session.scalars(select(EngineerIdentityMap)).all():
        _bucket_add(buckets, row.engineer_name, row.wecom_userid)
    for row in session.scalars(select(WorkOrder)).all():
        _bucket_add(buckets, row.engineer_name, row.engineer_wecom_userid)
    for row in session.scalars(select(ScheduleAssignment)).all():
        _bucket_add(buckets, row.engineer_name, row.engineer_userid)
    return sorted(buckets.values(), key=lambda item: item.name)


def _index_members(members: Iterable[WeComMember]) -> tuple[dict[str, list[WeComMember]], dict[str, list[WeComMember]]]:
    by_name: dict[str, list[WeComMember]] = {}
    by_phone: dict[str, list[WeComMember]] = {}
    for member in members:
        by_name.setdefault(member.name, []).append(member)
        if member.mobile:
            by_phone.setdefault(member.mobile, []).append(member)
    return by_name, by_phone


def _member_payload(member: WeComMember) -> dict[str, Any]:
    return {
        "userid": member.userid,
        "name": member.name,
        "mobile_suffix": member.mobile[-4:] if member.mobile else "",
        "department": list(member.department),
        "department_names": list(member.department_names),
        "position": member.position,
        "staff_role": member.staff_role,
    }


def _default_skill_row() -> dict[str, bool]:
    return {issue_type: True for issue_type in ISSUE_TYPES}


def build_sync_plan(local_engineers: list[LocalEngineer], members: list[WeComMember], match_by: list[str]) -> dict[str, Any]:
    by_name, by_phone = _index_members(members)
    current_userid_owners: dict[str, set[str]] = {}
    for local in local_engineers:
        for userid in local.current_userids:
            if is_deliverable_wecom_userid(userid):
                current_userid_owners.setdefault(userid, set()).add(local.name)
    planned: list[dict[str, Any]] = []
    unmatched: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []

    for local in local_engineers:
        candidates: list[tuple[str, WeComMember]] = []
        if "name" in match_by:
            candidates.extend(("name", item) for item in by_name.get(local.name, []))
        if "phone" in match_by:
            for phone in sorted(local.phones):
                candidates.extend(("phone", item) for item in by_phone.get(phone, []))

        unique: dict[str, tuple[str, WeComMember]] = {}
        for reason, member in candidates:
            unique.setdefault(member.userid, (reason, member))

        if not unique:
            unmatched.append(
                {
                    "engineer_name": local.name,
                    "current_userids": sorted(local.current_userids),
                    "reason": "no matching WeCom member by configured match rules",
                }
            )
            continue
        if len(unique) > 1:
            conflicts.append(
                {
                    "engineer_name": local.name,
                    "current_userids": sorted(local.current_userids),
                    "reason": "multiple matching WeCom members",
                    "candidates": [_member_payload(item[1]) for item in unique.values()],
                }
            )
            continue

        reason, member = next(iter(unique.values()))
        other_owners = sorted(name for name in current_userid_owners.get(member.userid, set()) if name != local.name)
        if other_owners:
            conflicts.append(
                {
                    "engineer_name": local.name,
                    "current_userids": sorted(local.current_userids),
                    "reason": "target userid already belongs to another local engineer",
                    "existing_owners": other_owners,
                    "candidates": [_member_payload(member)],
                }
            )
            continue
        deliverable_current = [item for item in local.current_userids if is_deliverable_wecom_userid(item)]
        non_target_userids = [item for item in local.current_userids if item != member.userid]
        if member.userid in local.current_userids and not non_target_userids:
            continue
        if any(item != member.userid for item in deliverable_current):
            conflicts.append(
                {
                    "engineer_name": local.name,
                    "current_userids": sorted(local.current_userids),
                    "reason": "existing deliverable userid differs from WeCom member",
                    "candidates": [_member_payload(member)],
                }
            )
            continue
        planned.append(
            {
                "engineer_name": local.name,
                "current_userids": sorted(local.current_userids),
                "target_userid": member.userid,
                "matched_by": reason,
                "wecom_member": _member_payload(member),
            }
        )

    return {
        "planned_updates": planned,
        "unmatched": unmatched,
        "conflicts": conflicts,
    }


def apply_sync_plan(session: Session, plan: dict[str, Any]) -> dict[str, int]:
    counts = {
        "engineer_identity_map": 0,
        "work_orders": 0,
        "schedule_assignments": 0,
    }
    for item in plan.get("planned_updates", []):
        name = clean(item.get("engineer_name"))
        target_userid = clean(item.get("target_userid"))
        if not name or not is_valid_wecom_userid_from_contacts(target_userid):
            continue

        identity = session.scalar(select(EngineerIdentityMap).where(EngineerIdentityMap.engineer_name == name))
        if identity is None:
            identity = EngineerIdentityMap(
                engineer_id=target_userid,
                engineer_name=name,
                wecom_userid=target_userid,
                source="wecom_contacts",
                active=1,
            )
            session.add(identity)
            counts["engineer_identity_map"] += 1
        elif identity.wecom_userid != target_userid or identity.active != 1:
            identity.engineer_id = target_userid
            identity.wecom_userid = target_userid
            identity.source = "wecom_contacts"
            identity.active = 1
            counts["engineer_identity_map"] += 1

        counts["work_orders"] += session.execute(
            update(WorkOrder)
            .where(WorkOrder.engineer_name == name)
            .values(engineer_wecom_userid=target_userid)
        ).rowcount
        counts["schedule_assignments"] += session.execute(
            update(ScheduleAssignment)
            .where(ScheduleAssignment.engineer_name == name)
            .values(engineer_userid=target_userid)
        ).rowcount
    return counts


def reference_db_path(raw_config: dict[str, Any], reference_db: str | None = None) -> str:
    if reference_db:
        return str(Path(reference_db).resolve())
    jdy = raw_config.get("jiandaoyun") or {}
    path = clean(jdy.get("snapshot_db_path")) or clean(jdy.get("local_db_path"))
    if not path:
        raise RuntimeError("缺少 jiandaoyun.snapshot_db_path/local_db_path，无法同步大工中工名单。")
    return path


def _load_current_snapshot_row(conn) -> Any:
    row = conn.execute(
        """
        SELECT *
        FROM jdy_reference_snapshots
        WHERE is_current = 1
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is not None:
        return row
    return conn.execute(
        """
        SELECT *
        FROM jdy_reference_snapshots
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()


def build_staff_snapshot_patch(snapshot_payload: dict[str, Any], members: list[WeComMember]) -> dict[str, Any]:
    """Build a patch that makes WeCom the source of truth for senior/junior lists."""

    senior_members = sorted((item for item in members if item.staff_role == "senior"), key=lambda item: item.name)
    junior_members = sorted((item for item in members if item.staff_role == "junior"), key=lambda item: item.name)
    old_senior_skills = snapshot_payload.get("senior_skills") if isinstance(snapshot_payload.get("senior_skills"), dict) else {}
    old_staff_schedule = snapshot_payload.get("staff_schedule") if isinstance(snapshot_payload.get("staff_schedule"), dict) else {}
    old_engineer_userids = snapshot_payload.get("engineer_userids") if isinstance(snapshot_payload.get("engineer_userids"), dict) else {}
    old_customers = snapshot_payload.get("customers") if isinstance(snapshot_payload.get("customers"), dict) else {}

    senior_names = {item.name for item in senior_members}
    junior_names = {item.name for item in junior_members}
    member_by_name = {item.name: item for item in [*senior_members, *junior_members]}
    new_senior_skills: dict[str, dict[str, bool]] = {}
    new_staff_schedule: dict[str, dict[str, Any]] = {}
    new_engineer_userids = dict(old_engineer_userids)

    for member in senior_members:
        old_skills = dict(old_senior_skills.get(member.name) or {})
        new_senior_skills[member.name] = old_skills if any(old_skills.values()) else _default_skill_row()
        schedule = dict(old_staff_schedule.get(member.name) or {})
        schedule.setdefault("available_date", None)
        schedule.setdefault("last_task", None)
        schedule["wecom_userid"] = member.userid
        new_staff_schedule[member.name] = schedule

    for member in [*senior_members, *junior_members]:
        new_engineer_userids[member.name] = member.userid

    new_customers: dict[str, Any] = {}
    customer_updates = 0
    for key, value in old_customers.items():
        if not isinstance(value, dict):
            new_customers[key] = value
            continue
        row = dict(value)
        if clean(row.get("senior_maintenance")) and clean(row.get("senior_maintenance")) not in senior_names:
            row["senior_maintenance"] = None
            customer_updates += 1
        if clean(row.get("junior_maintenance")) and clean(row.get("junior_maintenance")) not in junior_names:
            row["junior_maintenance"] = None
            customer_updates += 1
        new_customers[key] = row

    return {
        "senior_members": [_member_payload(item) for item in senior_members],
        "junior_members": [_member_payload(item) for item in junior_members],
        "senior_removed": sorted(set(old_senior_skills) - senior_names),
        "senior_added": sorted(senior_names - set(old_senior_skills)),
        "junior_names": sorted(junior_names),
        "customer_assignment_cleared": customer_updates,
        "snapshot_updates": {
            "senior_skills": new_senior_skills,
            "staff_schedule": new_staff_schedule,
            "engineer_userids": new_engineer_userids,
            "customers": new_customers,
        },
    }


def apply_staff_snapshot_patch(raw_config: dict[str, Any], members: list[WeComMember], reference_db: str | None = None) -> dict[str, Any]:
    db_path = reference_db_path(raw_config, reference_db)
    import sqlite3

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = _load_current_snapshot_row(conn)
        if row is None:
            raise RuntimeError(f"No reference snapshot available in {db_path}")
        payload = json.loads(row["snapshot_json"])
        patch = build_staff_snapshot_patch(payload, members)
        payload.update(patch["snapshot_updates"])
        row_counts = json.loads(row["row_counts_json"] or "{}")
        row_counts["senior_skills"] = len(payload.get("senior_skills") or {})
        row_counts["staff_schedule"] = len(payload.get("staff_schedule") or {})
        payload["row_counts"] = row_counts
        with conn:
            conn.execute(
                """
                UPDATE jdy_reference_snapshots
                SET snapshot_json = ?, row_counts_json = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(row_counts, ensure_ascii=False, separators=(",", ":")),
                    row["id"],
                ),
            )
        return {
            "reference_db": db_path,
            "snapshot_id": row["snapshot_id"],
            "senior_count": len(patch["senior_members"]),
            "junior_count": len(patch["junior_members"]),
            "senior_added": patch["senior_added"],
            "senior_removed": patch["senior_removed"],
            "customer_assignment_cleared": patch["customer_assignment_cleared"],
        }
    finally:
        conn.close()


def parse_match_by(value: str) -> list[str]:
    items = [item.strip() for item in value.split(",") if item.strip()]
    invalid = [item for item in items if item not in {"name", "phone"}]
    if invalid:
        raise ValueError(f"--match-by only supports name,phone; invalid={','.join(invalid)}")
    return items or ["name", "phone"]


def build_report(
    *,
    mode: str,
    secret_source: str,
    department_ids: list[int],
    members: list[WeComMember],
    plan: dict[str, Any],
    staff_patch: dict[str, Any] | None = None,
    applied_counts: dict[str, int] | None = None,
    staff_apply_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "mode": mode,
        "secret_source": secret_source,
        "department_count": len(department_ids),
        "member_count": len(members),
        "senior_member_count": len([item for item in members if item.staff_role == "senior"]),
        "junior_member_count": len([item for item in members if item.staff_role == "junior"]),
        "planned_update_count": len(plan.get("planned_updates", [])),
        "unmatched_count": len(plan.get("unmatched", [])),
        "conflict_count": len(plan.get("conflicts", [])),
        "planned_updates": plan.get("planned_updates", []),
        "unmatched": plan.get("unmatched", []),
        "conflicts": plan.get("conflicts", []),
        "staff_snapshot_patch": staff_patch or {},
        "applied_counts": applied_counts or {},
        "staff_snapshot_apply_result": staff_apply_result or {},
    }


def error_report(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, WeComContactError):
        return {
            "status": "FAILED",
            "endpoint": exc.endpoint,
            "errcode": exc.code,
            "errmsg": exc.message,
            "hint": public_error_hint(exc.code, exc.message),
            "planned_updates": [],
            "unmatched": [],
            "conflicts": [],
        }
    return {
        "status": "FAILED",
        "error": str(exc),
        "planned_updates": [],
        "unmatched": [],
        "conflicts": [],
    }


def run_sync(
    *,
    config_path: str | None = None,
    db_path: str | None = None,
    apply: bool = False,
    match_by: list[str] | None = None,
    sync_staff_snapshot: bool = True,
    reference_db: str | None = None,
    client: WeComContactClient | None = None,
) -> dict[str, Any]:
    raw_config = load_config(config_path)
    corp_id, secret, secret_source = wecom_credentials(raw_config)
    contact_client = client or WeComContactClient(corp_id, secret)
    members, department_ids = contact_client.all_members()
    if not members:
        raise WeComContactError(0, "member list is empty", "user/list")

    engine = create_db_engine(raw_config, db_path)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with SessionLocal() as session:
        plan = build_sync_plan(load_local_engineers(session), members, match_by or ["name", "phone"])
        applied_counts: dict[str, int] | None = None
        if apply:
            applied_counts = apply_sync_plan(session, plan)
            session.commit()
        else:
            session.rollback()
    engine.dispose()
    staff_patch = None
    staff_apply_result = None
    if sync_staff_snapshot:
        import sqlite3

        ref_path = reference_db_path(raw_config, reference_db)
        conn = sqlite3.connect(ref_path)
        conn.row_factory = sqlite3.Row
        try:
            row = _load_current_snapshot_row(conn)
            if row is None:
                raise RuntimeError(f"No reference snapshot available in {ref_path}")
            staff_patch = build_staff_snapshot_patch(json.loads(row["snapshot_json"]), members)
        finally:
            conn.close()
        if apply:
            staff_apply_result = apply_staff_snapshot_patch(raw_config, members, reference_db)
    return build_report(
        mode="apply" if apply else "dry-run",
        secret_source=secret_source,
        department_ids=department_ids,
        members=members,
        plan=plan,
        staff_patch=staff_patch,
        applied_counts=applied_counts,
        staff_apply_result=staff_apply_result,
    )


def _parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sync Enterprise WeCom contact userids into repair dispatch identity tables.")
    parser.add_argument("--config", help="Path to app-config YAML. Defaults to APP_CONFIG_PATH or deploy/config/app-config.yaml.")
    parser.add_argument("--db", help="SQLite database path override. Defaults to database.url from config.")
    parser.add_argument("--dry-run", action="store_true", help="Only output the audit report. This is the default.")
    parser.add_argument("--apply", action="store_true", help="Apply planned non-conflicting updates to the database.")
    parser.add_argument("--match-by", default="name,phone", help="Comma-separated match rules: name,phone.")
    parser.add_argument("--reference-db", help="Reference snapshot SQLite path. Defaults to jiandaoyun.snapshot_db_path/local_db_path.")
    parser.add_argument("--skip-staff-snapshot", action="store_true", help="Do not report/apply senior and junior staff snapshot changes.")
    parser.add_argument("--output", help="Optional path to write the JSON report.")
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.apply and args.dry_run:
        raise SystemExit("--apply and --dry-run cannot be used together")

    try:
        report = run_sync(
            config_path=args.config,
            db_path=args.db,
            apply=bool(args.apply),
            match_by=parse_match_by(args.match_by),
            sync_staff_snapshot=not args.skip_staff_snapshot,
            reference_db=args.reference_db,
        )
        report["status"] = "OK"
        exit_code = 0
    except Exception as exc:
        report = error_report(exc)
        exit_code = 1

    output = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(output + "\n", encoding="utf-8")
    print(output)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
