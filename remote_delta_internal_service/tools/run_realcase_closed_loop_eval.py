#!/usr/bin/env python3
"""Run a closed-loop real-case evaluation against the deployed repair service.

The script is intentionally ASCII-only. Chinese values are represented with
unicode escapes so uploads through Windows shells and SSH keep the payload text
intact.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
import time
from typing import Any
import urllib.error
import urllib.request


DEFAULT_ROOT = Path("/mnt/data/services/delta_internal_service")
DEFAULT_API_BASE = "http://127.0.0.1:18080/customer_request/api"
DEFAULT_CASE_IDS = [
    "KHFK2026031305854",
    "KHFK2026031205853",
    "KHFK2026031305858",
    "KHFK2026031305856",
    "KHFK2026031305855",
]


CASE_FIXTURES: dict[str, dict[str, Any]] = {
    "KHFK2026031305854": {
        "scenario": "expected_correct_glass_regulator",
        "source_request_no": "KHFK2026031305854",
        "customer_name": "\u5bdf\u54c8\u7d20\u7164\u77ff",
        "vehicle_plate": "\u5bdfDZ1005",
        "location": "\u5bdf\u54c8\u7d20\u7164\u77ff",
        "problem_type": "\u8d28\u4fdd\u671f\u5185\u7ef4\u4fee(\u514d\u8d39)",
        "problem_desc": "\u73bb\u7483\u5347\u964d\u5668\u574f",
        "service_suspension": True,
        "expected_part_code": "JS-Z-5001-00876-00-5",
        "expected_part_name": "\u524d\u4fa7\u9762\u5de6\u8f66\u95e8\u73bb\u7483\u5347\u964d\u5668\u7ec4\u4ef6 \u89c4\u683c\uff1a5001-00876",
        "expected_system_recommend": "\u65b9\u6848\u4e09",
        "expected_diff": "\u7cfb\u7edf\u5206\u6790\u6b63\u786e",
    },
    "KHFK2026031205853": {
        "scenario": "expected_correct_tire_wear",
        "source_request_no": "KHFK2026031205853",
        "customer_name": "\u90ed\u5bb6\u6e7e\u7164\u77ff",
        "vehicle_plate": "\u90edK.DR007",
        "location": "\u90ed\u5bb6\u6e7e\u7164\u77ff",
        "problem_type": "\u5927\u5305\u4e13\u4e1a\u5316\u7ef4\u4fee",
        "problem_desc": "\u8f6e\u80ce\u78e8\u5e73",
        "service_suspension": False,
        "expected_part_code": "XS-Z-3100-00013-00-5",
        "expected_part_name": "\u8f6e\u80ce \u89c4\u683c:7.5R16 14\u82b1\u7eb9 CB999",
        "expected_system_recommend": "\u65b9\u6848\u4e09",
        "expected_diff": "\u7cfb\u7edf\u5206\u6790\u6b63\u786e",
    },
    "KHFK2026031305858": {
        "scenario": "known_part_and_staff_mismatch_tailgate_lock",
        "source_request_no": "KHFK2026031305858",
        "customer_name": "\u90ed\u5bb6\u6e7e\u7164\u77ff",
        "vehicle_plate": "\u90edK.DR005",
        "location": "\u90ed\u5bb6\u6e7e\u7164\u77ff",
        "problem_type": "\u5927\u5305\u4e13\u4e1a\u5316\u7ef4\u4fee",
        "problem_desc": "\u540e\u5927\u7bb1\u95e8\u9501\u574f\u4e86",
        "service_suspension": False,
        "expected_part_code": "JS-Z-6105-00002-01-5",
        "expected_part_name": "\u8f66\u95e8\u9501ST(\u5de5\u7a0b\u8f66\u95e8\u9501\u5851\u6599\u624b\u67c4) \u89c4\u683c:502\u578b(\u53f3)",
        "expected_system_recommend": "\u65b9\u6848\u4e00",
        "expected_diff": "\u4e0d\u80fd\u6b63\u786e\u5339\u914d\u6599\u53f7\u53ca\u7ef4\u4fee\u4eba\u5458\n\uff08\u5f53\u524d\u77ff\u6709\u5927\u5de5\u3001\u4e2d\u5de5\u540c\u65f6\u9a7b\u77ff\uff09",
    },
    "KHFK2026031305856": {
        "scenario": "known_sparse_description_wrong_actual_aux_controller",
        "source_request_no": "KHFK2026031305856",
        "customer_name": "\u5927\u67f3\u5854\u7164\u77ff",
        "vehicle_plate": "R2057",
        "location": "\u5927\u67f3\u5854\u7164\u77ff",
        "problem_type": "\u5927\u5305\u4e13\u4e1a\u5316\u7ef4\u4fee",
        "problem_desc": "\u70e7\u4fdd\u9669",
        "service_suspension": True,
        "expected_part_code": "ZC-T-3800-00003-03-5",
        "expected_part_name": "\u672c\u5b89\u7535\u6e90 \uff08\u5185\u7f6e\uff09",
        "expected_system_recommend": "\u65b9\u6848\u4e00",
        "expected_diff": "\u63d0\u62a5\u9519\u8bef\uff0c\u65b9\u6848\u9519\u8bef\uff0c\u5b9e\u4e3a\u8f85\u52a9\u63a7\u5236\u5668\u574f\n\uff08\u63d0\u62a5\u5185\u5bb9\u53ef\u53c2\u8003\u4fe1\u606f\u592a\u5c11\uff0c\u53ef\u6309\u65b9\u6848\u4e00\u6267\u884c\uff09",
    },
    "KHFK2026031305855": {
        "scenario": "known_vehicle_type_mismatch_wiper",
        "source_request_no": "KHFK2026031305855",
        "customer_name": "\u5bdf\u54c8\u7d20\u7164\u77ff",
        "vehicle_plate": "\u5bdfDG5038",
        "location": "\u5bdf\u54c8\u7d20\u7164\u77ff",
        "problem_type": "\u8d28\u4fdd\u671f\u5185\u7ef4\u4fee(\u514d\u8d39)",
        "problem_desc": "\u96e8\u522e\u574f",
        "service_suspension": True,
        "expected_part_code": "JS-Z-5205-0011+P6:R6",
        "expected_part_name": "\u96e8\u5237\u7ec4\u4ef6(\u53cc\u6746\u96e8\u5237) \u56fe\u53f7\uff1a5205-00117 S0",
        "expected_system_recommend": "\u65b9\u6848\u4e09",
        "expected_diff": "\u7cfb\u7edf\u5206\u6790\u9519\u8bef\uff0c\u5206\u6790\u4e3a5BA\u8f66\u578b\uff0c\u5b9e\u4e3a5J\n\uff08\u975e\u516c\u5171\u4ef6\uff0c\u672a\u5339\u914d\u8f66\u578b\uff09",
    },
}


def now_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def read_rows(csv_dir: Path, name: str) -> list[dict[str, str]]:
    path = csv_dir / f"{name}.csv"
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def counts(csv_dir: Path) -> dict[str, int]:
    names = [
        "repair_requests",
        "async_jobs",
        "request_processing_results",
        "request_plans",
        "notification_outbox",
        "notification_logs",
        "work_orders",
        "schedule_assignments",
    ]
    return {name: len(read_rows(csv_dir, name)) for name in names}


def parse_json(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def post_json(api_base: str, path: str, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        api_base.rstrip("/") + path,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8")
        return json.loads(raw) if raw else {}


def compact_text(value: Any, limit: int = 260) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    if len(text) > limit:
        return text[:limit] + "...<truncated>"
    return text


def payload_from_case(case: dict[str, Any], batch_id: str) -> dict[str, Any]:
    source_no = case["source_request_no"]
    return {
        "customer_name": case["customer_name"],
        "customer_phone": "00000000000",
        "vehicle_plate": case["vehicle_plate"],
        "location": case["location"],
        "problem_type": case["problem_type"],
        "problem_desc": f"{case['problem_desc']} | \u771f\u5b9e\u6848\u4f8b\u95ed\u73af\u8bc4\u6d4b {batch_id} \u6765\u6e90\u5355\u53f7 {source_no}",
        "service_suspension": bool(case["service_suspension"]),
        "attachments": [],
        "wechat_openid": f"realcase-eval-{batch_id}-{source_no}",
    }


def set_mode(mode: str, updated_by: str) -> dict[str, Any]:
    from app.core.config import get_settings
    from app.services.notification_mode import get_notification_mode, set_notification_mode

    settings = get_settings()
    before = get_notification_mode(settings)
    if before.get("mode") == mode:
        return before
    return set_notification_mode(settings, mode, updated_by=updated_by)


def get_mode() -> dict[str, Any]:
    from app.core.config import get_settings
    from app.services.notification_mode import get_notification_mode

    return get_notification_mode(get_settings())


def terminal_for_requests(csv_dir: Path, request_ids: set[str]) -> bool:
    jobs = [
        row
        for row in read_rows(csv_dir, "async_jobs")
        if row.get("biz_id") in request_ids and row.get("job_type") == "GENERATE_PLANS"
    ]
    if len(jobs) < len(request_ids):
        return False
    latest: dict[str, dict[str, str]] = {}
    for row in jobs:
        latest[row.get("biz_id", "")] = row
    return all(row.get("status") in {"DONE", "FAILED"} for row in latest.values())


def selected_plan_name(plans: list[dict[str, Any]]) -> str:
    for plan in plans:
        content = plan.get("content") if isinstance(plan.get("content"), dict) else {}
        summary = str(plan.get("summary") or content.get("summary") or "")
        task_content = str(plan.get("task_content") or content.get("task_content") or "")
        if plan.get("selected") or content.get("selected") or "\u0044\u0065\u006c\u0074\u0061 \u63a8\u8350" in summary or "\u0044\u0065\u006c\u0074\u0061 \u63a8\u8350" in task_content:
            return str(plan.get("title") or plan.get("plan_code") or "")
    return ""


def plan_name_to_expected(title: str) -> str:
    if "\u65b9\u6848A" in title:
        return "\u65b9\u6848\u4e00"
    if "\u65b9\u6848B" in title:
        return "\u65b9\u6848\u4e8c"
    if "\u65b9\u6848C" in title:
        return "\u65b9\u6848\u4e09"
    return ""


def classify_case(case: dict[str, Any], generated: dict[str, Any]) -> dict[str, Any]:
    diff = str(case.get("expected_diff") or "")
    request_status = generated.get("request", {}).get("status") or ""
    processor_status = generated.get("processor_status") or ""
    selected_title = generated.get("selected_plan_title") or ""
    selected_expected = plan_name_to_expected(selected_title)
    expected_recommend = str(case.get("expected_system_recommend") or "")
    contains_internal = any(
        marker in "\n".join(plan.get("task_content", "") for plan in generated.get("plans", []))
        for marker in ("\u601d\u8003\u8fc7\u7a0b", "\u63a8\u7406\u8fc7\u7a0b", "\u5019\u9009\u6765\u6e90")
    )
    has_engineering = all(bool(plan.get("proposal_engineering")) for plan in generated.get("plans", [])) if generated.get("plans") else False
    material_codes = set(generated.get("material_codes") or [])
    expected_code = str(case.get("expected_part_code") or "")
    matched_expected_part = bool(expected_code and expected_code in material_codes)
    material_ok = matched_expected_part or not expected_code

    expected_correct = "\u7cfb\u7edf\u5206\u6790\u6b63\u786e" in diff and "\u4e0d\u6b63\u786e" not in diff and "\u9519\u8bef" not in diff
    if expected_correct:
        if request_status == "PENDING_REVIEW" and processor_status == "completed" and has_engineering and material_ok and not contains_internal:
            result = "pass"
        else:
            result = "fail"
    else:
        result = "diagnostic"

    return {
        "expected_correct": expected_correct,
        "result": result,
        "selected_expected_label": selected_expected,
        "selected_matches_excel": bool(selected_expected and selected_expected == expected_recommend),
        "matched_expected_part": matched_expected_part,
        "has_proposal_engineering": has_engineering,
        "contains_internal_text": contains_internal,
    }


def collect_case(csv_dir: Path, case: dict[str, Any], created: dict[str, Any]) -> dict[str, Any]:
    request_id = str(created.get("request_id") or "")
    requests = [row for row in read_rows(csv_dir, "repair_requests") if row.get("id") == request_id]
    jobs = [row for row in read_rows(csv_dir, "async_jobs") if row.get("biz_id") == request_id]
    processing = [row for row in read_rows(csv_dir, "request_processing_results") if row.get("request_id") == request_id]
    plan_rows = [row for row in read_rows(csv_dir, "request_plans") if row.get("request_id") == request_id]
    logs = [row for row in read_rows(csv_dir, "notification_logs") if row.get("biz_id") == request_id]
    outbox = [row for row in read_rows(csv_dir, "notification_outbox") if row.get("biz_id") == request_id]

    parsed_processing = parse_json(processing[-1].get("result_json") if processing else "", {})
    analysis = parsed_processing.get("analysis") if isinstance(parsed_processing.get("analysis"), dict) else {}
    plans: list[dict[str, Any]] = []
    for row in sorted(plan_rows, key=lambda item: item.get("plan_code") or ""):
        content = parse_json(row.get("content_json"), {})
        proposal = content.get("delta_proposal") if isinstance(content.get("delta_proposal"), dict) else {}
        engineering = content.get("proposal_engineering") if isinstance(content.get("proposal_engineering"), dict) else {}
        plans.append(
            {
                "plan_code": row.get("plan_code"),
                "title": row.get("title"),
                "summary": row.get("summary"),
                "selected": bool(content.get("selected") or "\u0044\u0065\u006c\u0074\u0061 \u63a8\u8350" in str(row.get("summary") or "")),
                "task_content": str(content.get("task_content") or ""),
                "task_preview": compact_text(content.get("task_content")),
                "delta_proposal": {
                    "station": proposal.get("station"),
                    "scheduled_date": proposal.get("scheduled_date"),
                    "staff": proposal.get("staff"),
                    "distance": proposal.get("distance"),
                    "distance_source": proposal.get("distance_source"),
                    "total_cost": proposal.get("total_cost"),
                    "total_revenue": proposal.get("total_revenue"),
                    "total_profit": proposal.get("total_profit"),
                    "dispatch_status": proposal.get("dispatch_status"),
                    "review_flags": proposal.get("review_flags") or [],
                },
                "proposal_engineering": {
                    "proposal_key": engineering.get("proposal_key"),
                    "generated_by": engineering.get("generated_by"),
                    "review_flags": engineering.get("review_flags") or [],
                    "spares": engineering.get("spares") or [],
                },
            }
        )

    material_codes = []
    spare_required = analysis.get("spare_required") if isinstance(analysis.get("spare_required"), dict) else {}
    material_codes.extend(str(code) for code in spare_required.keys())
    for item in plans:
        for spare in item.get("proposal_engineering", {}).get("spares") or []:
            if isinstance(spare, dict) and spare.get("spare_code"):
                material_codes.append(str(spare["spare_code"]))

    generated = {
        "source_case": case,
        "created": created,
        "request": requests[-1] if requests else {},
        "latest_job": jobs[-1] if jobs else {},
        "processor_status": processing[-1].get("processor_status") if processing else "",
        "trace_id": processing[-1].get("trace_id") if processing else "",
        "analysis": {
            "confirmed_issue": analysis.get("confirmed_issue"),
            "issue_type": analysis.get("issue_type"),
            "repair_plan": analysis.get("repair_plan"),
            "dispatch_status": analysis.get("dispatch_status"),
            "spare_required": spare_required,
            "spare_unknown": analysis.get("spare_unknow") or analysis.get("spare_unknown") or {},
            "similar_cases": analysis.get("similar_cases") or [],
            "manual_review_reasons_readable": analysis.get("manual_review_reasons_readable") or [],
        },
        "plans": plans,
        "selected_plan_title": selected_plan_name(plans),
        "material_codes": sorted(set(material_codes)),
        "notification_logs": [
            {
                "biz_type": row.get("biz_type"),
                "receiver": row.get("receiver"),
                "message_type": row.get("message_type"),
                "status": row.get("status"),
                "request_payload": parse_json(row.get("request_payload"), {}),
                "response_payload": parse_json(row.get("response_payload"), {}),
                "created_at": row.get("created_at"),
            }
            for row in logs
        ],
        "notification_outbox": [
            {
                "biz_type": row.get("biz_type"),
                "receiver": row.get("receiver"),
                "status": row.get("status"),
                "retry_count": row.get("retry_count"),
                "last_error": row.get("last_error"),
            }
            for row in outbox
        ],
    }
    generated["classification"] = classify_case(case, generated)
    return generated


def build_recommendations(results: list[dict[str, Any]]) -> list[dict[str, str]]:
    recommendations: list[dict[str, str]] = []
    for result in results:
        case = result["source_case"]
        cls = result["classification"]
        if result.get("processor_status") != "completed":
            recommendations.append(
                {
                    "case": case["source_request_no"],
                    "type": "display",
                    "message": "\u8be5\u6848\u4f8b\u672a\u5f62\u6210\u4e09\u4e2a\u65b9\u6848\uff0c\u9875\u9762\u9700\u660e\u786e\u5c55\u793a\u5904\u7406\u72b6\u6001\u548c\u4eba\u5de5\u590d\u6838\u539f\u56e0\u3002",
                }
            )
        if not cls["has_proposal_engineering"]:
            recommendations.append(
                {
                    "case": case["source_request_no"],
                    "type": "prompt",
                    "message": "\u65b9\u6848\u7f3a\u5c11 proposal_engineering\uff0c\u9700\u68c0\u67e5\u65b9\u6848 Agent \u56de\u9000\u6216\u5c55\u793a\u63a5\u7ebf\u3002",
                }
            )
        if cls["contains_internal_text"]:
            recommendations.append(
                {
                    "case": case["source_request_no"],
                    "type": "display",
                    "message": "\u65b9\u6848\u6587\u6848\u4ecd\u542b\u5185\u90e8\u601d\u8003/\u5019\u9009\u6765\u6e90\uff0c\u9700\u5728\u6e32\u67d3\u5c42\u8fc7\u6ee4\u3002",
                }
            )
        if case["expected_part_code"] and not cls["matched_expected_part"]:
            recommendations.append(
                {
                    "case": case["source_request_no"],
                    "type": "deterministic_followup",
                    "message": "\u672a\u547d\u4e2d Excel \u671f\u671b\u7269\u6599\u7f16\u7801\uff0c\u672c\u8f6e\u4e0d\u6539\u5339\u914d\u7b97\u6cd5\uff0c\u9700\u5217\u5165\u7269\u6599/\u8f66\u578b\u6570\u636e\u4e13\u9879\u3002",
                }
            )
        if not cls["selected_matches_excel"]:
            recommendations.append(
                {
                    "case": case["source_request_no"],
                    "type": "prompt_or_policy_review",
                    "message": "\u63a8\u8350\u65b9\u6848\u4e0e Excel \u6807\u6ce8\u4e0d\u4e00\u81f4\uff0c\u9700\u4eba\u5de5\u5224\u65ad\u662f\u7b56\u7565\u53d8\u66f4\u8fd8\u662f\u65b9\u6848\u8868\u8fbe\u95ee\u9898\u3002",
                }
            )
    return recommendations


def write_markdown(report: dict[str, Any], path: Path) -> None:
    lines = [
        "# Real Case Closed Loop Evaluation",
        "",
        f"- batch_id: `{report['batch_id']}`",
        f"- created_at: `{report['created_at']}`",
        f"- original_notification_mode: `{report['notification_mode_before'].get('mode')}`",
        f"- restored_notification_mode: `{report['notification_mode_after'].get('mode')}`",
        f"- counts_delta: `{json.dumps(report['count_delta'], ensure_ascii=False, sort_keys=True)}`",
        "",
        "## Summary",
        "",
        f"- cases: {len(report['results'])}",
        f"- pass: {report['summary']['pass']}",
        f"- fail: {report['summary']['fail']}",
        f"- diagnostic: {report['summary']['diagnostic']}",
        "",
        "## Cases",
        "",
    ]
    for item in report["results"]:
        case = item["source_case"]
        cls = item["classification"]
        lines.extend(
            [
                f"### {case['source_request_no']} {case['scenario']}",
                "",
                f"- request_no: `{item.get('request', {}).get('request_no', '')}`",
                f"- source_desc: {case['problem_desc']}",
                f"- processor_status: `{item.get('processor_status')}` / request_status: `{item.get('request', {}).get('status', '')}`",
                f"- selected_plan: {item.get('selected_plan_title') or 'N/A'}",
                f"- excel_recommend: {case.get('expected_system_recommend')}",
                f"- expected_diff: {compact_text(case.get('expected_diff'), 500)}",
                f"- classification: `{cls['result']}`",
                f"- selected_matches_excel: `{cls['selected_matches_excel']}`",
                f"- matched_expected_part: `{cls['matched_expected_part']}`",
                f"- material_codes: `{', '.join(item.get('material_codes') or [])}`",
                f"- notifications: `{json.dumps([{k: n.get(k) for k in ('biz_type', 'receiver', 'status')} for n in item.get('notification_logs', [])], ensure_ascii=False)}`",
                "",
            ]
        )
        for plan in item.get("plans", []):
            proposal = plan.get("delta_proposal") or {}
            lines.append(
                f"  - {plan.get('title')}: cost={proposal.get('total_cost')} quote={proposal.get('total_revenue')} profit={proposal.get('total_profit')} distance={proposal.get('distance')} staff={proposal.get('staff')}"
            )
        lines.append("")
    lines.extend(["## Recommendations", ""])
    for rec in report.get("recommendations") or []:
        lines.append(f"- `{rec['type']}` {rec['case']}: {rec['message']}")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run real-case closed-loop evaluation.")
    parser.add_argument("--root", default=str(DEFAULT_ROOT))
    parser.add_argument("--api-base", default=DEFAULT_API_BASE)
    parser.add_argument("--batch-id", default="")
    parser.add_argument("--case-id", action="append", dest="case_ids")
    parser.add_argument("--wait-seconds", type=int, default=1800)
    parser.add_argument("--request-timeout", type=int, default=900)
    parser.add_argument("--skip-worker-run-once", action="store_true")
    parser.add_argument("--keep-notification-mode", action="store_true")
    args = parser.parse_args()

    root = Path(args.root)
    csv_dir = root / ".local/runtime/business-csv"
    batch_id = args.batch_id or f"realcase-eval-{now_stamp()}"
    case_ids = args.case_ids or DEFAULT_CASE_IDS
    selected_cases = [CASE_FIXTURES[case_id] for case_id in case_ids]
    report_dir = root / ".local/reports" / batch_id
    report_dir.mkdir(parents=True, exist_ok=True)

    created_at = datetime.now().isoformat(timespec="seconds")
    before_counts = counts(csv_dir)
    mode_before = get_mode()
    created: dict[str, dict[str, Any]] = {}
    worker_runs: list[dict[str, Any]] = []
    mode_after = mode_before

    try:
        set_mode("internal_test", updated_by=batch_id)
        for case in selected_cases:
            payload = payload_from_case(case, batch_id)
            response = post_json(args.api_base, "/mini/requests", payload, timeout=args.request_timeout)
            created[case["source_request_no"]] = response
            print("created " + json.dumps({"source": case["source_request_no"], **response}, ensure_ascii=False))

        request_ids = {str(item.get("request_id")) for item in created.values() if item.get("request_id")}
        deadline = time.time() + args.wait_seconds
        while time.time() < deadline:
            if not args.skip_worker_run_once:
                try:
                    worker_runs.append(post_json(args.api_base, "/internal/worker/run-once", {}, timeout=args.request_timeout))
                    print("worker_run " + json.dumps(worker_runs[-1], ensure_ascii=False))
                except (urllib.error.URLError, TimeoutError, TimeoutError) as exc:
                    worker_runs.append({"error": repr(exc)})
                    print("worker_error " + repr(exc))
            if terminal_for_requests(csv_dir, request_ids):
                break
            time.sleep(5)

        for _ in range(3):
            if args.skip_worker_run_once:
                break
            try:
                worker_runs.append(post_json(args.api_base, "/internal/worker/run-once", {}, timeout=args.request_timeout))
            except Exception as exc:  # pragma: no cover - diagnostics only
                worker_runs.append({"error": repr(exc)})
    finally:
        if not args.keep_notification_mode:
            set_mode(str(mode_before.get("mode") or "internal_test"), updated_by=f"{batch_id}-restore")
        mode_after = get_mode()

    results = [
        collect_case(csv_dir, case, created.get(case["source_request_no"], {}))
        for case in selected_cases
    ]
    summary = {"pass": 0, "fail": 0, "diagnostic": 0}
    for item in results:
        result = item.get("classification", {}).get("result") or "diagnostic"
        summary[result] = summary.get(result, 0) + 1
    after_counts = counts(csv_dir)
    report = {
        "batch_id": batch_id,
        "created_at": created_at,
        "root": str(root),
        "api_base": args.api_base,
        "notification_mode_before": mode_before,
        "notification_mode_after": mode_after,
        "before_counts": before_counts,
        "after_counts": after_counts,
        "count_delta": {key: after_counts.get(key, 0) - before_counts.get(key, 0) for key in before_counts},
        "created": created,
        "worker_runs": worker_runs,
        "summary": summary,
        "results": results,
    }
    report["recommendations"] = build_recommendations(results)
    json_path = report_dir / "realcase-closed-loop-report.json"
    md_path = report_dir / "realcase-closed-loop-report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(report, md_path)
    print("report_json=" + str(json_path))
    print("report_md=" + str(md_path))
    print("summary=" + json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
