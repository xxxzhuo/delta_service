"""Adapter between the host repair workflow and `delta_customer_request`.

The vendored Delta service has a backend-friendly API, but it deliberately does
not know about this application's SQLAlchemy models or review tables. This file
is the boundary: it maps a `RepairRequest` payload into the Delta contract, calls
the processor with the configured reference-data snapshot, and converts the
result into existing `RequestPlan`-compatible dictionaries plus a structured
status for the worker.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re
from typing import Any

from app.core.config import Settings
from app.core.timezone import beijing_today
from app.services.delta_reference_data import DeltaReferenceDataService
from app.services.internal_users import find_internal_user, find_internal_user_by_name
from app.services.schedule_windows import build_scheduled_at, parse_scheduled_at
from delta_customer_request import (
    HistoryRetrievalStageConfig,
    IssueAnalysisStageConfig,
    LLMConfig,
    MatchingConfig,
    MaterialMatchingStageConfig,
    OpenAnalysisConfig,
    ProposalPolicyConfig,
    ReferenceDataSnapshot,
    SemanticConfig,
    ServiceConfig,
    process_customer_request,
)
from delta_customer_request.core.vehicle_plate import normalize_vehicle_plate
from delta_customer_request.core.config import WorkflowConfig as DeltaWorkflowConfig
from delta_customer_request.core.proposals.builder import build_proposals
from delta_customer_request.core.staffing.senior_candidates import build_senior_candidates
from semantic_kernel_lite.config import LLMSettings, create_llm_client
from semantic_kernel_lite.llm.base import LLMRequest


@dataclass
class DeltaGenerationResult:
    """Worker-facing outcome from one Delta processing call.

    `plans` contains only records compatible with `RequestPlan.content_json`.
    `result` keeps the complete Delta response envelope so the worker can store
    the raw audit payload even when no reviewable plan is generated.
    """

    status: str
    plans: list[dict[str, Any]]
    result: dict[str, Any]
    processor_name: str = 'delta_customer_request'


def build_delta_service_config(settings: Settings) -> ServiceConfig:
    """Translate host settings into the vendored Delta service config."""

    delta = settings.delta_processor
    open_analysis = OpenAnalysisConfig(
        history_retrieval=HistoryRetrievalStageConfig(
            mode=delta.open_analysis.history_retrieval.mode,
            top_k_raw=delta.open_analysis.history_retrieval.top_k_raw,
            top_k_context=delta.open_analysis.history_retrieval.top_k_context,
            weak_case_delta=delta.open_analysis.history_retrieval.weak_case_delta,
            allow_conflict_cases_in_context=delta.open_analysis.history_retrieval.allow_conflict_cases_in_context,
        ),
        issue_analysis=IssueAnalysisStageConfig(
            mode=delta.open_analysis.issue_analysis.mode,
            prompt_profile=delta.open_analysis.issue_analysis.prompt_profile,
            save_intermediate_steps=delta.open_analysis.issue_analysis.save_intermediate_steps,
            max_context_cases=delta.open_analysis.issue_analysis.max_context_cases,
            summary_output_level=delta.open_analysis.issue_analysis.summary_output_level,
        ),
        material_matching=MaterialMatchingStageConfig(
            mode=delta.open_analysis.material_matching.mode,
            candidate_top_k=delta.open_analysis.material_matching.candidate_top_k,
            ambiguity_margin=delta.open_analysis.material_matching.ambiguity_margin,
            require_code_map_match=delta.open_analysis.material_matching.require_code_map_match,
            mark_similar_materials=delta.open_analysis.material_matching.mark_similar_materials,
            save_candidate_trace=delta.open_analysis.material_matching.save_candidate_trace,
        ),
    )
    return ServiceConfig(
        matching=MatchingConfig(
            history_similarity_threshold=delta.matching.history_similarity_threshold,
            history_similarity_floor=delta.matching.history_similarity_floor,
            history_similarity_step=delta.matching.history_similarity_step,
            material_match_threshold=delta.matching.material_match_threshold,
            max_similar_records=delta.matching.max_similar_records,
        ),
        proposal_policy=ProposalPolicyConfig(
            travel_cost_per_km=delta.proposal_policy.travel_cost_per_km,
            distance_included_km=delta.proposal_policy.distance_included_km,
            urgent_emergency_threshold=delta.proposal_policy.urgent_emergency_threshold,
            urgent_sum_threshold=delta.proposal_policy.urgent_sum_threshold,
            default_reorder_days_text=delta.proposal_policy.default_reorder_days_text,
        ),
        artifact_mode=delta.artifact_mode,
        agent_mode=delta.agent_mode,
        open_analysis=open_analysis,
        semantic=SemanticConfig(
            enabled=delta.semantic.enabled,
            embedding_provider=delta.semantic.embedding_provider,
            embedding_model=delta.semantic.embedding_model,
            reranker_provider=delta.semantic.reranker_provider,
            index_backend=delta.semantic.index_backend,
            cache_dir=delta.semantic.cache_dir,
            top_k_history=delta.semantic.top_k_history,
            top_k_materials=delta.semantic.top_k_materials,
        ),
        llm=LLMConfig(
            provider=delta.llm.provider,
            model=delta.llm.model,
            base_url=delta.llm.base_url,
            api_key=delta.llm.api_key,
            timeout_seconds=delta.llm.timeout_seconds,
            fallback_to_textual=delta.llm.fallback_to_textual,
            require_json=delta.llm.require_json,
        ),
    )


def build_delta_request_payload(request_payload: dict[str, Any]) -> dict[str, Any]:
    """Build the stable Delta request shape from a persisted repair request.

    The worker passes a plain dictionary instead of the ORM object so this helper
    stays easy to unit-test and does not pull SQLAlchemy into the adapter. Missing
    optional fields are folded into a readable description rather than failing
    before the Delta service can return its own structured validation errors.
    """

    created_at = request_payload.get('created_at')
    if isinstance(created_at, datetime):
        request_date = created_at.date().isoformat()
    else:
        request_date = str(created_at or beijing_today().isoformat())[:10]

    description_parts = [
        f"问题类型：{request_payload.get('problem_type') or '未填写'}",
        f"问题描述：{request_payload.get('problem_desc') or '未填写'}",
        f"报修地点：{request_payload.get('location') or '未填写'}",
    ]
    customer_name = request_payload.get('customer_name')
    if customer_name:
        description_parts.append(f"提交客户：{customer_name}")

    return {
        'request_id': str(request_payload.get('request_no') or request_payload.get('request_id') or '').strip(),
        'request_date': request_date,
        'car_id': normalize_vehicle_plate(request_payload.get('vehicle_plate')),
        'description': '；'.join(description_parts),
        'service_suspension': bool(request_payload.get('service_suspension')),
    }


class DeltaPlanGenerator:
    """Generate reviewable plans by calling `delta_customer_request`.

    The generator intentionally does not create work orders. Even a completed
    Delta result is converted into candidate plans and sent through the existing
    human review gate, matching the phase-one deployment decision in the plan.
    """

    def __init__(
        self,
        settings: Settings,
        reference_data_service: DeltaReferenceDataService | None = None,
    ) -> None:
        self.settings = settings
        self.reference_data_service = reference_data_service or DeltaReferenceDataService(settings)
        self._text_llm_client: Any | None = None

    def generate(self, request_payload: dict[str, Any]) -> DeltaGenerationResult:
        """Run the Delta processor and return a worker-facing outcome."""

        delta_request = build_delta_request_payload(request_payload)
        snapshot = self.reference_data_service.current_snapshot()
        result = process_customer_request(
            request=delta_request,
            reference_data=snapshot,
            config=build_delta_service_config(self.settings),
            trace_id=str(request_payload.get('trace_id') or request_payload.get('request_no') or ''),
        )
        result_payload = result.to_dict()
        status = str(result_payload.get('status') or 'failed')
        plans = self._plans_from_result(status, result_payload, snapshot)
        self._attach_readable_manual_review_reasons(status, result_payload, plans)
        return DeltaGenerationResult(
            status=status,
            plans=plans,
            result=result_payload,
        )

    def _attach_readable_manual_review_reasons(
        self,
        status: str,
        result: dict[str, Any],
        plans: list[dict[str, Any]],
    ) -> None:
        """Attach dispatcher-readable manual-review reasons to the stored result."""

        if status not in {'human_fallback', 'waiting_spare', 'failed'}:
            return

        analysis = result.get('analysis') if isinstance(result.get('analysis'), dict) else {}
        fallback_key = 'human_fallback' if status == 'human_fallback' else 'waiting_spare' if status == 'waiting_spare' else ''
        fallback = result.get(fallback_key) if fallback_key and isinstance(result.get(fallback_key), dict) else {}
        errors = result.get('errors') or []
        first_error = errors[0] if errors and isinstance(errors[0], dict) else {}

        readable_reasons: list[str] = []
        summary = ''
        llm_optimized = False
        for plan in plans:
            if not isinstance(plan, dict):
                continue
            if not summary:
                summary = str(plan.get('manual_review_reason_summary') or '').strip()
            for reason in plan.get('manual_review_reasons_readable') or []:
                text = str(reason or '').strip()
                if text and text not in readable_reasons:
                    readable_reasons.append(text)
            llm_optimized = llm_optimized or bool(plan.get('manual_review_reason_llm_optimized') or plan.get('llm_text_optimized'))

        reason_lines = self._manual_review_reason_lines(result, analysis, fallback, first_error)
        if not readable_reasons:
            readable = self._llm_manual_plan_text_overrides(
                plan_code='A',
                reason='需要人工确认',
                manual_reasons=reason_lines,
                analysis=analysis,
                fallback=fallback,
                first_error=first_error,
                base_task_content='；'.join(reason_lines),
            )
            for reason in readable.get('manual_review_reasons_readable') or []:
                text = str(reason or '').strip()
                if text and text not in readable_reasons:
                    readable_reasons.append(text)
            summary = summary or str(readable.get('summary') or '').strip()
            llm_optimized = bool(readable)

        readable_reasons = readable_reasons or reason_lines
        summary = summary or '；'.join(readable_reasons)
        if not readable_reasons and not summary:
            return

        targets: list[dict[str, Any]] = []
        if isinstance(analysis, dict):
            targets.append(analysis)
        if isinstance(fallback, dict) and fallback is not analysis:
            targets.append(fallback)
        for target in targets:
            target['manual_review_reasons_readable'] = readable_reasons
            target['manual_review_reason_summary'] = summary
            if llm_optimized:
                target['manual_review_reason_llm_optimized'] = True

    def _plans_from_result(self, status: str, result: dict[str, Any], snapshot: ReferenceDataSnapshot) -> list[dict[str, Any]]:
        """Convert a Delta status payload into existing review-plan records."""

        if status == 'completed':
            analysis = result.get('analysis') or {}
            proposals = analysis.get('proposals') or {}
            selected_name = analysis.get('selected_proposal_name') or 'cost_optimized'
            plan_specs = self._proposal_plan_specs(proposals)
            plans = [
                self._proposal_to_plan(
                    plan_code=code,
                    label=label,
                    proposal_name=proposal_name,
                    proposal=proposals.get(proposal_name) or {},
                    analysis=analysis,
                    order=result.get('order') or {},
                    selected=proposal_name == selected_name,
                    snapshot=snapshot,
                )
                for code, label, proposal_name in plan_specs
                if proposals.get(proposal_name)
            ]
            return plans or [self._manual_plan('A', result, 'Delta 已完成分析，但未返回可审核候选方案')]

        if status == 'human_fallback':
            return self._human_fallback_plans(result, snapshot) or [
                self._manual_plan('A', result, '物料无法自动匹配，需要人工确认后派工')
            ]

        if status == 'waiting_spare':
            return self._human_fallback_plans(result, snapshot) or [
                self._manual_plan('A', result, '备件库存或物料链路需要人工确认后派工')
            ]

        if status == 'failed' and self._requires_human_review(result):
            return [self._manual_plan('A', result, 'Delta 无法自动完成，需要调度员人工确认车辆/档案后处理')]

        return []

    def _human_fallback_plans(self, result: dict[str, Any], snapshot: ReferenceDataSnapshot) -> list[dict[str, Any]]:
        """Build A/B/C dispatch plans even when materials still need manual review."""

        analysis = dict(result.get('analysis') or result.get('human_fallback') or result.get('waiting_spare') or {})
        fallback = result.get('human_fallback') or result.get('waiting_spare') or {}
        request_info = analysis.get('request_info') if isinstance(analysis.get('request_info'), dict) else {}
        car_id = normalize_vehicle_plate(request_info.get('car_id') or request_info.get('vehicle_plate') or '')
        request_date = str(request_info.get('request_date') or '')[:10]
        if not car_id or not request_date:
            return []
        vehicle = snapshot.vehicles.get(car_id) or {}
        customer_name = vehicle.get('customer_name') or request_info.get('customer_name') or ''
        customer_info = snapshot.customers.get(customer_name) or {}
        if not vehicle or not customer_info:
            return []

        issue_type = str(analysis.get('issue_type') or fallback.get('issue_type') or '机械').strip()
        if issue_type not in {'机械', '电气', '液压', '软件'}:
            issue_type = '机械'
        analysis['spare_required'] = analysis.get('spare_required') or fallback.get('spare_required') or {}
        analysis['senior_maintenance_candidates'] = analysis.get('senior_maintenance_candidates') or build_senior_candidates(
            issue_type=issue_type,
            customer_info=customer_info,
            senior_skills=snapshot.senior_skills,
            staff_schedule=snapshot.staff_schedule,
            customers=snapshot.customers,
            distance_matrix=snapshot.distance_matrix,
        )
        proposals = build_proposals(
            request_date=request_date,
            customer_info=customer_info,
            analysis=analysis,
            config=DeltaWorkflowConfig(
                travel_cost_per_km=self.settings.delta_processor.proposal_policy.travel_cost_per_km,
                distance_included_km=self.settings.delta_processor.proposal_policy.distance_included_km,
            ),
        )
        errors = result.get('errors') or []
        first_error = errors[0] if errors and isinstance(errors[0], dict) else {}
        reason_lines = self._manual_review_reason_lines(result, analysis, fallback, first_error)
        base_reason_text = '；'.join(reason_lines) or '物料需人工确认后再派工'
        readable_reason_payload = self._llm_manual_plan_text_overrides(
            plan_code='A',
            reason='物料需人工确认后派工',
            manual_reasons=reason_lines,
            analysis=analysis,
            fallback=fallback,
            first_error=first_error,
            base_task_content=base_reason_text,
        )
        readable_reasons = readable_reason_payload.get('manual_review_reasons_readable') or []
        reason_text = '；'.join(str(item) for item in readable_reasons if str(item).strip()) or base_reason_text
        reason_summary = str(readable_reason_payload.get('summary') or reason_text).strip()
        proposal_lookup = dict(proposals)
        if proposals.get('fatest_response') and not proposal_lookup.get('fastest_response'):
            proposal_lookup['fastest_response'] = proposals['fatest_response']
        plan_specs = self._proposal_plan_specs(proposal_lookup)
        plans: list[dict[str, Any]] = []
        for code, label, proposal_name in plan_specs:
            proposal = dict(proposal_lookup.get(proposal_name) or {})
            proposal['material_price_status'] = 'price_pending'
            proposal['requires_material_review'] = True
            proposal['total_cost'] = None
            proposal['total_revenue'] = None
            proposal['total_profit'] = None
            proposal['total_price'] = None
            plan = self._proposal_to_plan(
                plan_code=code,
                label=label,
                proposal_name=proposal_name,
                proposal=proposal,
                analysis=analysis,
                order={},
                selected=False,
                snapshot=snapshot,
            )
            service_warehouse = (plan.get('business_snapshot') or {}).get('customer', {}).get('warehouse') or '待确认仓库'
            dispatch_station = proposal.get('station') or service_warehouse
            distance_text = self._format_metric(proposal.get('distance'), 'km')
            plan['summary'] = (
                f"{label}：仅作工程师和时间候选；物料/价格需人工确认；"
                f"矿点参考距离：{distance_text}"
            )
            plan['task_content'] = '\n'.join(
                [
                    f"故障确认：{analysis.get('confirmed_issue') or fallback.get('confirmed_issue') or '待人工确认'}",
                    f"维修结论：{analysis.get('repair_plan') or fallback.get('repair_plan') or '待调度员确认物料与维修动作'}",
                    f"方案定位：{label}仅用于比较工程师、时间和到场安排，当前不能直接派工。",
                    f"到场候选：工程师{plan.get('engineer_name') or '待分配'}，时间{plan.get('scheduled_at') or '待确认'}，出工站点{dispatch_station}。",
                    f"物料状态：已进入人工复核，最终物料编码、数量、价格和库存确认前不计算物料+工时成本、报价或毛利。",
                    f"人工确认事项：{reason_text}",
                    f"调度参考：矿点参考距离{distance_text}（客户矿点档案，价格确认后用于上门服务费/超距费计算），服务仓{service_warehouse}。",
                    "说明：调度员确认物料和价格后，再选择工程师并下发工单。",
                ]
            ).strip()
            plan['delta_proposal'] = proposal
            proposal_engineering = plan.get('proposal_engineering')
            if isinstance(proposal_engineering, dict):
                proposal_engineering['requires_material_review'] = True
                costing = proposal_engineering.get('costing') if isinstance(proposal_engineering.get('costing'), dict) else {}
                costing['total_cost'] = None
                costing['total_quote'] = None
                costing['total_profit'] = None
                proposal_engineering['costing'] = costing
            plan['delta_fallback'] = fallback
            plan['delta_result_status'] = result.get('status')
            plan['requires_material_review'] = True
            plan['manual_review_reasons_readable'] = readable_reasons or reason_lines
            plan['manual_review_reason_summary'] = reason_summary
            if readable_reason_payload:
                plan['manual_review_reason_llm_optimized'] = True
            plans.append(plan)
        return plans

    @staticmethod
    def _requires_human_review(result: dict[str, Any]) -> bool:
        """Return whether a failed Delta result should still enter review."""

        for error in result.get('errors') or []:
            if isinstance(error, dict) and error.get('requires_human_review'):
                return True
        return False

    @staticmethod
    def _proposal_plan_specs(proposals: dict[str, Any]) -> list[tuple[str, str, str]]:
        """Return ordered, de-duplicated review-plan specs for Delta proposals.

        Delta may keep both the statement typo key (`fatest_response`) and the
        public key (`fastest_response`) for compatibility. The dispatcher should
        see the operational proposal once, so this adapter canonicalizes labels
        and removes duplicate staff assignments before assigning A/B/C codes.
        """

        label_by_key = {
            'cost_optimized': '最低成本方案',
            'fastest_response': '最快响应方案',
            'fatest_response': '最快响应方案',
            'best_value': '矿区负责人方案',
        }
        ordered_keys = ['fastest_response', 'fatest_response', 'cost_optimized', 'best_value']
        specs: list[tuple[str, str, str]] = []
        seen_aliases: set[str] = set()
        for key in ordered_keys:
            proposal = proposals.get(key)
            if not isinstance(proposal, dict):
                continue
            alias_group = 'fastest_response' if key in {'fastest_response', 'fatest_response'} else key
            if alias_group in seen_aliases:
                continue
            code = chr(ord('A') + len(specs))
            specs.append((code, label_by_key[key], key))
            seen_aliases.add(alias_group)
            if len(specs) == 3:
                break
        return specs

    def _proposal_to_plan(
        self,
        *,
        plan_code: str,
        label: str,
        proposal_name: str,
        proposal: dict[str, Any],
        analysis: dict[str, Any],
        order: dict[str, Any],
        selected: bool,
        snapshot: ReferenceDataSnapshot,
    ) -> dict[str, Any]:
        """Render one Delta proposal as a `RequestPlan.content_json` payload."""

        scheduled_at = self._scheduled_at(proposal)
        scheduled_date, schedule_window = parse_scheduled_at(scheduled_at)
        engineer_name, engineer_userid = self._engineer_from_proposal(proposal)
        if not engineer_userid and engineer_name:
            engineer_userid = snapshot.engineer_userids.get(engineer_name, '')
        engineer_name, engineer_userid = self._normalize_engineer_assignment(engineer_name, engineer_userid)
        business_snapshot = self._business_snapshot(analysis, snapshot)
        customer_snapshot = business_snapshot.get('customer') or {}
        materials_snapshot = business_snapshot.get('materials') or []
        service_warehouse = (
            next((item.get('warehouse') for item in materials_snapshot if isinstance(item, dict) and item.get('warehouse')), None)
            or customer_snapshot.get('warehouse')
            or '待确认仓库'
        )
        dispatch_station = proposal.get('station') or order.get('proposal', {}).get('station') or service_warehouse
        spare_summary = self._spare_summary(analysis.get('spare_required') or order.get('spare_required') or {})
        repair_plan = analysis.get('repair_plan') or order.get('repair_plan') or '请根据现场情况确认维修方案'
        confirmed_issue = analysis.get('confirmed_issue') or order.get('confirmed_issue') or '待确认故障'
        distance = proposal.get('distance')
        total_cost = proposal.get('total_cost')
        total_revenue = proposal.get('total_revenue')
        total_profit = proposal.get('total_profit')
        onsite_service_fee = proposal.get('onsite_service_fee')
        distance_surcharge = proposal.get('distance_surcharge')
        travel_fee = proposal.get('travel_fee')
        response_days = proposal.get('response_days')
        material_price_status = proposal.get('material_price_status') or 'priced'
        summary_parts = [
            f"服务仓：{service_warehouse}",
            f"出工站点：{dispatch_station}",
            f"矿点参考距离：{self._format_metric(distance, 'km')}",
            f"上门服务费：{onsite_service_fee if onsite_service_fee not in (None, '') and material_price_status != 'price_pending' else '价格待补'}",
            f"超距费：{distance_surcharge if distance_surcharge not in (None, '') and material_price_status != 'price_pending' else '价格待补'}",
            f"预计物料+工时成本：{total_cost if total_cost not in (None, '') and material_price_status != 'price_pending' else '价格待补'}",
            f"预计报价：{total_revenue if total_revenue not in (None, '') and material_price_status != 'price_pending' else '价格待补'}",
            f"预计毛利：{total_profit if total_profit not in (None, '') and material_price_status != 'price_pending' else '价格待补'}",
        ]
        if selected:
            summary_parts.insert(0, 'Delta 推荐')
        task_content = self._deterministic_task_content(
            label=label,
            proposal_name=proposal_name,
            confirmed_issue=confirmed_issue,
            repair_plan=repair_plan,
            spare_summary=spare_summary,
            station=service_warehouse,
            dispatch_station=dispatch_station,
            distance=distance,
            total_cost=total_cost,
            total_revenue=total_revenue,
            total_profit=total_profit,
            onsite_service_fee=onsite_service_fee,
            distance_surcharge=distance_surcharge,
            travel_fee=travel_fee,
            material_price_status=material_price_status,
            response_days=response_days,
            scheduled_at=scheduled_at,
            engineer_name=engineer_name,
            business_snapshot=business_snapshot,
        )
        proposal_engineering = self._proposal_engineering_plan(
            plan_code=plan_code,
            label=label,
            proposal_name=proposal_name,
            proposal=proposal,
            analysis=analysis,
            business_snapshot=business_snapshot,
            service_warehouse=service_warehouse,
            dispatch_station=dispatch_station,
            scheduled_at=scheduled_at,
            scheduled_date=scheduled_date,
            schedule_window=schedule_window,
            engineer_name=engineer_name,
            base_task_content=task_content,
        )
        engineered_task = str(proposal_engineering.get('task_content_text') or '').strip()
        if engineered_task:
            task_content = engineered_task
        base_plan = {
            'plan_code': plan_code,
            'title': f'方案{plan_code}：{label}',
            'summary': '；'.join(str(part) for part in summary_parts),
            'engineer_name': engineer_name,
            'engineer_wecom_userid': engineer_userid,
            'scheduled_at': scheduled_at,
            'assigned_engineer_name': engineer_name,
            'scheduled_date': scheduled_date,
            'schedule_window': schedule_window,
            'cost_strategy_text': proposal_engineering.get('cost_strategy_text') or '',
            'cost_strategy_points': proposal_engineering.get('cost_strategy_points') or [],
            'repair_action_points': proposal_engineering.get('repair_action_points') or [],
            'required_materials': proposal_engineering.get('required_materials') or [],
            'engineer_cost_breakdown': proposal_engineering.get('engineer_cost_breakdown') or {},
            'material_cost_breakdown': proposal_engineering.get('material_cost_breakdown') or {},
            'quote_breakdown': proposal_engineering.get('quote_breakdown') or {},
            'selected': selected,
            'task_content': task_content,
            'delta_proposal_name': proposal_name,
            'delta_proposal': proposal,
            'delta_order': order,
            'business_snapshot': business_snapshot,
            'proposal_engineering': proposal_engineering,
        }
        return base_plan | self._llm_plan_text_overrides(
            plan_code=plan_code,
            label=label,
            proposal_name=proposal_name,
            proposal=proposal,
            analysis=analysis,
            business_snapshot=business_snapshot,
            proposal_engineering=proposal_engineering,
            base_summary='；'.join(str(part) for part in summary_parts),
            base_task_content=task_content,
            selected=selected,
        )

    @staticmethod
    def _format_metric(value: Any, suffix: str = '') -> str:
        if value in (None, ''):
            return '待计算'
        return f'{value}{suffix}'

    @staticmethod
    def _strategy_action(label: str, proposal_name: str) -> str:
        text = f'{label} {proposal_name}'
        if '最快' in text or 'fast' in text:
            return '优先安排最早可到场工程师和最快可用物料，必要时可更换故障部件或总成，以最快恢复车辆运行。'
        if '最低' in text or 'cost' in text:
            return '优先检修具体损坏零件，控制物料和人工消耗，不直接更换整个部件或总成。'
        if '矿区负责人' in text or proposal_name == 'best_value':
            return '由当前矿区责任大工直接到场维修，利用其对客户矿点、车辆档案和现场环境的熟悉度，减少沟通成本并提高一次处理准确性。'
        return '在响应时间、维修成本、责任大工熟悉度和物料可得性之间取平衡，降低返工风险。'

    def _business_snapshot(self, analysis: dict[str, Any], snapshot: ReferenceDataSnapshot) -> dict[str, Any]:
        request_info = analysis.get('request_info') if isinstance(analysis.get('request_info'), dict) else {}
        car_id = normalize_vehicle_plate(
            request_info.get('car_id')
            or request_info.get('vehicle_plate')
            or analysis.get('car_id')
            or analysis.get('vehicle_plate')
            or ''
        )
        vehicle = dict(snapshot.vehicles.get(car_id) or {})
        customer_name = (
            vehicle.get('customer_name')
            or request_info.get('customer_name')
            or analysis.get('customer_name')
            or ''
        )
        customer = dict(snapshot.customers.get(str(customer_name)) or {})
        materials = self._material_rows(analysis.get('spare_required') or {})
        return {'vehicle': vehicle, 'customer': customer, 'materials': materials}

    @staticmethod
    def _proposal_output_key(plan_code: str, proposal_name: str) -> str:
        if proposal_name in {'fastest_response', 'fatest_response'}:
            return 'A_fastest_response'
        if proposal_name == 'cost_optimized':
            return 'B_lowest_cost'
        if proposal_name == 'best_value':
            return 'C_mine_owner'
        return f'{plan_code}_{proposal_name or "proposal"}'

    @staticmethod
    def _string_list(value: Any, *, max_items: int = 8) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value[:max_items] if str(item).strip()]
        if isinstance(value, str) and value.strip():
            return [value.strip()]
        return []

    @staticmethod
    def _number_or_none(value: Any) -> float | None:
        try:
            if value in (None, ''):
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _issue_type_focus(issue_type: Any) -> list[str]:
        text = str(issue_type or '').strip()
        focus_by_type = {
            '电池': ['高压安全互锁', 'BMS/SOC/SOH', '温度与压差', '绝缘状态', '充放电异常记录'],
            '电气': ['线束与接插件', '控制器与继电器', '保险与传感器', '绝缘状态', '通讯链路'],
            '制动': ['制动油液/气压', '制动片与制动泵', '管路泄漏', '驻车制动', '制动响应一致性'],
            '转向': ['转向泵/转向缸', '拉杆与紧固件', '油路泄漏', '间隙与异响', '转向响应'],
            '驱动': ['电机与控制器输出', '减速器', '传动轴/半轴', '异响与温升', '紧固与润滑'],
            '液压': ['油液液位与污染', '泵/阀/油缸', '管路泄漏', '压力保持', '动作响应'],
            '机械': ['结构件', '紧固件', '磨损/变形/异响', '润滑状态', '安全防护件'],
            '软件': ['故障码', '控制参数', '通讯链路', '版本状态', '复位与标定记录'],
            '通讯': ['通讯链路', '终端连接', '控制参数', '版本状态', '复位与标定记录'],
        }
        for key, focus in focus_by_type.items():
            if key in text:
                return focus
        return focus_by_type['机械']

    def _engineering_materials(self, spares: dict[str, Any]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for code, item in (spares or {}).items():
            payload = item if isinstance(item, dict) else {'name': str(item)}
            pricing = payload.get('pricing_info') if isinstance(payload.get('pricing_info'), dict) else {}
            price_missing = bool(payload.get('price_missing') or pricing.get('price_missing'))
            stock = self._number_or_none(payload.get('warehouse_stock'))
            rows.append(
                {
                    'spare_code': str(code),
                    'new_code': str(payload.get('new_code') or code),
                    'name': str(payload.get('new_name') or payload.get('name') or code),
                    'quantity': payload.get('quantity') or 1,
                    'warehouse': payload.get('warehouse_info') or payload.get('warehouse') or '待确认仓库',
                    'stock_status': 'in_stock' if payload.get('inventory_default_available') or (stock is not None and stock > 0) else 'unknown',
                    'price_status': 'price_pending' if price_missing else 'priced',
                    'unit_cost': pricing.get('unit_cost'),
                    'labor_cost': pricing.get('labor_cost'),
                    'total_price': pricing.get('total_price'),
                    'usage_reason': payload.get('review_note') or payload.get('match_evidence', {}).get('reason') or '匹配当前故障维修动作',
                    'code_map_missing': bool(payload.get('code_map_missing')),
                    'review_required': bool(payload.get('review_required') or payload.get('code_map_missing') or price_missing),
                }
            )
        return rows

    def _engineering_costing(self, *, proposal: dict[str, Any], materials: list[dict[str, Any]]) -> dict[str, Any]:
        price_pending = str(proposal.get('material_price_status') or '') == 'price_pending'
        material_cost = 0.0
        labor_cost = 0.0
        for item in materials:
            quantity = self._number_or_none(item.get('quantity')) or 1.0
            unit_cost = self._number_or_none(item.get('unit_cost'))
            item_labor = self._number_or_none(item.get('labor_cost'))
            if unit_cost is None or item_labor is None or item.get('price_status') != 'priced':
                price_pending = True
                continue
            material_cost += quantity * unit_cost
            labor_cost += quantity * item_labor
        if price_pending:
            return {
                'material_cost': None,
                'labor_cost': None,
                'total_cost': None,
                'total_quote': None,
                'total_profit': None,
                'onsite_service_fee': proposal.get('onsite_service_fee'),
                'distance_surcharge': proposal.get('distance_surcharge'),
                'travel_fee': proposal.get('travel_fee'),
                'cost_note': '价格待补，成本不得估算；报价需包含上门服务费和超距费。',
            }
        return {
            'material_cost': round(material_cost, 2),
            'labor_cost': round(labor_cost, 2),
            'total_cost': proposal.get('total_cost'),
            'total_quote': proposal.get('total_revenue'),
            'total_profit': proposal.get('total_profit'),
            'onsite_service_fee': proposal.get('onsite_service_fee'),
            'distance_surcharge': proposal.get('distance_surcharge'),
            'travel_fee': proposal.get('travel_fee'),
            'cost_note': '成本只含物料和人工；报价包含物料/安装价、上门服务费和超距费。',
        }

    def _proposal_review_flags(self, *, proposal: dict[str, Any], materials: list[dict[str, Any]]) -> list[str]:
        flags = [str(item).strip() for item in proposal.get('review_flags') or [] if str(item).strip()]
        if proposal.get('dispatch_status') == 'needs_review':
            flags.append('该方案需要调度员复核后才能派工。')
        for item in materials:
            if item.get('code_map_missing'):
                flags.append(f"{item['name']} 一料多码映射缺失，需人工复核。")
            if item.get('price_status') != 'priced':
                flags.append(f"{item['name']} 价格待补，不能计算成本。")
        seen: set[str] = set()
        return [item for item in flags if not (item in seen or seen.add(item))]

    @staticmethod
    def _proposal_engineering_schema() -> dict[str, Any]:
        list_string = {'type': 'array', 'items': {'type': 'string'}}
        return {
            'type': 'object',
            'properties': {
                'summary': {'type': 'string'},
                'repair_scope': {'type': 'object'},
                'task_content': {
                    'type': 'object',
                    'properties': {
                        'cost_strategy_points': list_string,
                        'cost_strategy_text': {'type': 'string'},
                        'preparation': list_string,
                        'safety_isolation': list_string,
                        'diagnosis_steps': list_string,
                        'repair_steps': list_string,
                        'test_and_acceptance': list_string,
                        'handover_requirements': list_string,
                    },
                },
                'risk_control': {'type': 'array', 'items': {'type': 'object'}},
                'review_flags': list_string,
                'selection_reason': {'type': 'string'},
            },
            'required': ['summary', 'task_content', 'risk_control', 'review_flags', 'selection_reason'],
        }

    @staticmethod
    def _proposal_engineering_system_prompt() -> str:
        return (
            '你是矿用防爆电动车售后维修方案工程师，同时具备售后调度审核经验。'
            '你的任务是基于程序已确定的售后请求、车辆档案、矿点档案、故障分析、备件清单、库存价格、'
            '大工排班和 A/B/C 方案事实，生成给调度和一线维修工看的结论式维修方案。'
            '只能使用 raw_proposal 和 spares 中已有的工程师、日期、站点、服务仓、物料、编码、数量、价格、成本、报价、毛利、上门服务费、超距费和矿点参考距离。'
            '不得新增或修改物料、人员、仓库、价格、库存、日期、距离；不得把矿点参考距离写成实时驾车距离。'
            '方案正文只写一段正常业务表达的维修结论，不分点，不介绍方案出发点，不写指导步骤，不使用“建议、优先、可以、先”等建议式措辞，'
            '不重复故障表现、故障原因分析或故障确认结论；这些内容由处理器结果区域展示。'
            'A 方案是最快响应方案，维修结论写成“更换某某新件/总成”这类明确处理结果，不解释为什么快。'
            'B 方案是最低成本方案，维修结论写成“维修某某损坏零件”这类明确处理结果；如果当前只有总成件，只能写成总成价格作为复核上限，不得写成直接更换总成。'
            'C 方案是矿区负责人方案，维修结论写成责任大工处理具体故障和已确认物料，不解释责任大工优势。'
            '不要输出详细维修步骤、现场诊断步骤、测试验收、交付要求或中工内容；措辞要简洁明确、结论式表达。'
            '只返回 JSON object，不要 Markdown，不要输出思考过程、推理过程、候选来源或内部判断链路。'
        )

    @staticmethod
    def _clean_repair_action_text(value: Any) -> str:
        text = str(value or '').strip()
        if not text:
            return '现场确认后执行维修。'
        forbidden_prefixes = ('故障确认：', '故障原因：', '原因分析：', '故障表现：')
        for prefix in forbidden_prefixes:
            text = text.replace(prefix, '')
        return text.strip() or '现场确认后执行维修。'

    @staticmethod
    def _looks_like_whole_component_replacement(value: Any) -> bool:
        text = str(value or '')
        markers = ('更换整套', '整套更换', '更换整个', '整个更换', '更换总成', '总成更换', '更换整组', '整组更换')
        return any(marker in text for marker in markers) or ('更换' in text and '总成' in text)

    def _violates_lowest_cost_repair_scope(self, value: Any) -> bool:
        text = str(value or '')
        if self._looks_like_whole_component_replacement(text):
            return True
        if '更换' not in text:
            return False
        safe_part_markers = ('小件', '具体损坏零件', '损坏零件', '保险', '密封件', '垫片', '螺栓', '接插件', '开关', '线束')
        return not any(marker in text for marker in safe_part_markers)

    def _repair_action_points(self, *, label: str, proposal_name: str, repair_plan: Any) -> list[str]:
        base_action = self._clean_repair_action_text(repair_plan)
        text = f'{label} {proposal_name}'
        if '最快' in text or 'fast' in text:
            return [
                f'维修结论：{self._repair_plan_sentence(label=label, proposal_name=proposal_name, repair_plan=base_action)}',
            ]
        if '最低' in text or 'cost' in text:
            if self._violates_lowest_cost_repair_scope(base_action):
                base_action = '当前自动方案偏整件/总成口径，总成价格作为复核上限，最低成本口径不按整件/总成更换执行。'
            else:
                base_action = '按已匹配故障部件控制维修范围，以小件、维修件或少物料方案降低成本。'
            return [
                f'维修结论：{self._repair_plan_sentence(label=label, proposal_name=proposal_name, repair_plan=base_action)}',
            ]
        if '矿区负责人' in text or proposal_name == 'best_value':
            return [
                f'维修结论：{self._repair_plan_sentence(label=label, proposal_name=proposal_name, repair_plan=base_action)}',
            ]
        return [base_action]

    @staticmethod
    def _material_subject(materials: list[dict[str, Any]] | None = None, spare_summary: Any = None) -> str:
        names: list[str] = []
        for item in materials or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or item.get('new_name') or item.get('spare_code') or '').strip()
            if name and name not in names:
                names.append(name)
        if not names and spare_summary:
            text = str(spare_summary).strip()
            if text and text != '未形成自动物料清单':
                first = text.split('；', 1)[0].strip()
                first = first.split('(', 1)[0].strip()
                if first:
                    names.append(first)
        subject = '、'.join(names[:2]).strip()
        subject = re.split(r'\s*规格[：:]\s*', subject, maxsplit=1)[0].strip()
        subject = re.split(r'\s*(?:编码|料号)[：:]\s*', subject, maxsplit=1)[0].strip()
        for suffix in ('组件', '总成', '总成件', '整件', '新件'):
            subject = subject.replace(suffix, '')
        return subject.strip(' 、，。；') or '故障部件'

    @staticmethod
    def _repair_result_phrase(subject: str, repair_plan: Any = None) -> str:
        text = f'{subject} {repair_plan or ""}'
        mapping = [
            (('玻璃升降器', '升降器'), '恢复车门玻璃升降功能'),
            (('轮胎',), '恢复车辆正常行驶'),
            (('门锁', '锁'), '恢复车门锁止功能'),
            (('雨刮',), '恢复雨刮刮水功能'),
            (('保险',), '排除烧保险故障并恢复电路供电'),
            (('控制器',), '恢复控制器工作'),
            (('十字节', '传动轴'), '消除传动间隙和异响'),
            (('制动', '刹车'), '恢复制动功能'),
            (('转向',), '恢复转向功能'),
            (('电池',), '恢复电池供电和车辆运行'),
        ]
        for keys, phrase in mapping:
            if any(key in text for key in keys):
                return phrase
        return '恢复对应部件正常工作'

    @staticmethod
    def _subject_from_repair_plan(repair_plan: Any) -> str:
        text = str(repair_plan or '').strip()
        if not text:
            return ''
        text = re.split(r'[，。；;]', text, maxsplit=1)[0].strip()
        if '并' in text:
            tail = text.rsplit('并', 1)[-1].strip()
            if tail:
                text = tail
        for verb in ('检查并更换', '检修并更换', '拆修', '更换', '维修', '检修', '检查', '处理', '排查'):
            if text.startswith(verb):
                text = text[len(verb):].strip()
                break
        text = re.split(r'\s*规格[：:]\s*', text, maxsplit=1)[0].strip()
        for suffix in ('组件', '总成', '总成件', '整件', '新件'):
            text = text.replace(suffix, '')
        return text.strip(' 、，。；')

    @classmethod
    def _repair_plan_sentence(
        cls,
        *,
        label: str,
        proposal_name: str,
        repair_plan: Any = None,
        materials: list[dict[str, Any]] | None = None,
        spare_summary: Any = None,
    ) -> str:
        text = f'{label} {proposal_name}'
        subject = cls._material_subject(materials, spare_summary)
        repair_text = str(repair_plan or '').strip()
        if subject == '故障部件':
            subject = cls._subject_from_repair_plan(repair_text) or subject
        result_phrase = cls._repair_result_phrase(subject, repair_text)
        if '最快' in text or 'fast' in text:
            return f'更换{subject}新件，{result_phrase}。'
        if '最低' in text or 'cost' in text:
            if repair_text and ('总成价格作为复核上限' in repair_text or cls._looks_like_whole_component_replacement(repair_text)):
                return f'维修{subject}损坏零件，保留总成件作为复核上限。'
            return f'维修{subject}损坏零件，{result_phrase}。'
        if '矿区负责人' in text or proposal_name == 'best_value':
            return f'矿区责任大工处理{subject}故障，{result_phrase}。'
        return f'处理{subject}故障，{result_phrase}。'

    @classmethod
    def _cost_strategy_text(
        cls,
        *,
        label: str,
        proposal_name: str,
        repair_plan: Any = None,
        materials: list[dict[str, Any]] | None = None,
        spare_summary: Any = None,
    ) -> str:
        return cls._repair_plan_sentence(
            label=label,
            proposal_name=proposal_name,
            repair_plan=repair_plan,
            materials=materials,
            spare_summary=spare_summary,
        )

    @staticmethod
    def _required_materials(materials: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for item in materials:
            rows.append(
                {
                    'name': item.get('name') or item.get('spare_code') or '未命名物料',
                    'spare_code': item.get('spare_code') or '',
                    'new_code': item.get('new_code') or item.get('spare_code') or '',
                    'quantity': item.get('quantity') or 1,
                    'warehouse': item.get('warehouse') or '待确认仓库',
                    'price_status': item.get('price_status') or 'unknown',
                    'unit_cost': item.get('unit_cost'),
                    'labor_cost': item.get('labor_cost'),
                    'quote_price': item.get('total_price'),
                    'review_required': bool(item.get('review_required')),
                }
            )
        return rows

    @staticmethod
    def _engineer_cost_breakdown_placeholder() -> dict[str, Any]:
        return {
            'distance_status': '待补充大工到矿距离表',
            'distance_km': None,
            'distance_cost': None,
            'time_cost_status': '待补充大工时间成本表',
            'time_cost': None,
            'included_in_quote': False,
            'note': '大工到矿距离和时间成本暂不参与本次报价计算。',
        }

    @staticmethod
    def _material_cost_breakdown(*, proposal: dict[str, Any], costing: dict[str, Any]) -> dict[str, Any]:
        return {
            'distance_source': proposal.get('distance_source') or 'customer_master_reference',
            'reference_distance_km': proposal.get('distance'),
            'distance_note': proposal.get('distance_note') or '客户矿点档案参考距离，仅用于上门服务费和超距费。',
            'included_km': proposal.get('distance_included_km'),
            'extra_distance_km': proposal.get('billable_extra_km'),
            'extra_fee_per_km': proposal.get('distance_extra_fee_per_km'),
            'onsite_service_fee': costing.get('onsite_service_fee'),
            'distance_surcharge': costing.get('distance_surcharge'),
            'travel_fee': costing.get('travel_fee'),
            'time_cost_status': '待补充物料到矿时间成本表',
            'time_cost': None,
            'included_in_quote': True,
        }

    @staticmethod
    def _quote_breakdown(*, proposal: dict[str, Any], costing: dict[str, Any]) -> dict[str, Any]:
        price_pending = costing.get('total_cost') in (None, '')
        return {
            'material_labor_cost': costing.get('total_cost'),
            'material_install_quote': None if price_pending else proposal.get('material_revenue'),
            'onsite_service_fee': costing.get('onsite_service_fee'),
            'distance_surcharge': costing.get('distance_surcharge'),
            'travel_fee': costing.get('travel_fee'),
            'total_quote': costing.get('total_quote'),
            'total_profit': costing.get('total_profit'),
            'engineer_distance_cost_included': False,
            'engineer_time_cost_included': False,
            'note': '最终报价不包含待补充的大工到矿距离成本和时间成本。',
        }

    def _proposal_engineering_plan(
        self,
        *,
        plan_code: str,
        label: str,
        proposal_name: str,
        proposal: dict[str, Any],
        analysis: dict[str, Any],
        business_snapshot: dict[str, Any],
        service_warehouse: str,
        dispatch_station: Any,
        scheduled_at: str,
        scheduled_date: str,
        schedule_window: str,
        engineer_name: str,
        base_task_content: str,
    ) -> dict[str, Any]:
        materials = self._engineering_materials(analysis.get('spare_required') or {})
        costing = self._engineering_costing(proposal=proposal, materials=materials)
        review_flags = self._proposal_review_flags(proposal=proposal, materials=materials)
        issue_type = analysis.get('issue_type') or '机械'
        cost_strategy_points = self._repair_action_points(
            label=label,
            proposal_name=proposal_name,
            repair_plan=analysis.get('repair_plan') or '先检查确认，确认后执行维修。',
        )
        cost_strategy_text = self._cost_strategy_text(
            label=label,
            proposal_name=proposal_name,
            repair_plan=analysis.get('repair_plan'),
            materials=materials,
        )
        required_materials = self._required_materials(materials)
        engineer_cost_breakdown = self._engineer_cost_breakdown_placeholder()
        material_cost_breakdown = self._material_cost_breakdown(proposal=proposal, costing=costing)
        quote_breakdown = self._quote_breakdown(proposal=proposal, costing=costing)
        base = {
            'proposal_key': self._proposal_output_key(plan_code, proposal_name),
            'strategy': label,
            'summary': self._strategy_action(label, proposal_name),
            'dispatch_facts': {
                'station': dispatch_station,
                'scheduled_date': scheduled_date or proposal.get('scheduled_date') or '',
                'schedule_window': schedule_window,
                'scheduled_at': scheduled_at,
                'staff': engineer_name,
                'customer_distance_reference_km': proposal.get('distance'),
                'service_warehouse': service_warehouse,
                'dispatch_status': proposal.get('dispatch_status') or analysis.get('dispatch_status') or 'ready_to_dispatch',
            },
            'repair_scope': {
                'confirmed_issue': analysis.get('confirmed_issue') or '待现场确认故障',
                'issue_type': issue_type,
                'work_objective': analysis.get('repair_plan') or '现场确认后执行维修',
                'not_in_scope': ['不得把矿点参考距离写成实时驾车距离', '不得使用未匹配物料'],
            },
            'task_content': {
                'cost_strategy_text': cost_strategy_text,
                'cost_strategy_points': cost_strategy_points,
                'repair_steps': cost_strategy_points,
                'preparation': [],
                'safety_isolation': [],
                'diagnosis_steps': [],
                'test_and_acceptance': [],
                'handover_requirements': [],
            },
            'spares': materials,
            'cost_strategy_text': cost_strategy_text,
            'cost_strategy_points': cost_strategy_points,
            'repair_action_points': cost_strategy_points,
            'required_materials': required_materials,
            'engineer_cost_breakdown': engineer_cost_breakdown,
            'material_cost_breakdown': material_cost_breakdown,
            'quote_breakdown': quote_breakdown,
            'costing': costing,
            'risk_control': [
                {'risk': '现场故障与历史证据不一致', 'control_measure': '先诊断确认，再执行更换或升级人工复核。'}
            ],
            'review_flags': review_flags,
            'selection_reason': self._strategy_action(label, proposal_name),
            'generated_by': 'deterministic_fallback',
        }
        payload = self._complete_text_json(
            task='repair_proposal_engineering',
            system_prompt=self._proposal_engineering_system_prompt(),
            user_payload={
                'plan_code': plan_code,
                'strategy_label': label,
                'proposal_name': proposal_name,
                'request_payload': analysis.get('request_info') or {},
                'car_specific': business_snapshot.get('vehicle') or {},
                'customer_specific': business_snapshot.get('customer') or {},
                'analysis': {
                    'confirmed_issue': analysis.get('confirmed_issue'),
                    'issue_type': issue_type,
                    'repair_plan': analysis.get('repair_plan'),
                    'emergency_grade': analysis.get('emergency_grade') or analysis.get('emregency_grade'),
                    'importance_grade': analysis.get('importance_grade'),
                    'risk_summary': analysis.get('risk_summary'),
                },
                'issue_type_focus': self._issue_type_focus(issue_type),
                'spare_required_enriched': materials,
                'senior_maintenance_candidates': analysis.get('senior_maintenance_candidates') or {},
                'raw_proposal': proposal,
                'fact_constraints': [
                    '不得改变 raw_proposal 中的工程师、日期、站点、成本、报价、毛利和距离。',
                    '不得新增 spares 中不存在的物料、编码、仓库、价格或库存。',
                    '矿点参考距离来自客户矿点档案，只用于上门服务费和超距费计算，不得写成实时驾车距离。',
                    '成本只含物料成本和人工成本；报价包含物料/安装价、上门服务费和超距费。',
                    '方案正文不得重复故障表现、故障原因分析或故障确认结论。',
                    'task_content 只写一段正常业务表达的结论式维修方案，不分点，不介绍方案出发点，不写详细维修步骤、现场诊断、测试验收、交付要求或中工。',
                    'A 方案写成更换具体新件或总成；B 方案写成维修具体损坏零件，禁止直接更换整个部件或总成，只能把总成价格作为复核上限；C 方案写成矿区负责人处理具体故障。',
                ],
            },
            response_schema=self._proposal_engineering_schema(),
        )
        if payload:
            base = self._merge_proposal_engineering_payload(base=base, payload=payload)
        base['task_content_text'] = self._render_proposal_engineering_text(base, fallback=base_task_content)
        return base

    def _merge_proposal_engineering_payload(self, *, base: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        merged = dict(base)
        merged['generated_by'] = 'llm_guarded'
        summary = self._clean_llm_text(payload.get('summary'), max_length=220)
        if summary and not self._looks_like_reasoning_text(summary):
            merged['summary'] = summary
        task_payload = payload.get('task_content') if isinstance(payload.get('task_content'), dict) else {}
        task_content = dict(merged['task_content'])
        text_value = self._clean_llm_text(task_payload.get('cost_strategy_text') or payload.get('cost_strategy_text'), max_length=320)
        if (
            text_value
            and not self._looks_like_reasoning_text(text_value)
            and not self._contains_plan_body_forbidden_fault_text(text_value)
            and not self._contains_cost_strategy_forbidden_text(text_value)
            and not (merged.get('proposal_key') == 'B_lowest_cost' and self._violates_lowest_cost_repair_scope(text_value))
        ):
            task_content['cost_strategy_text'] = text_value
            merged['cost_strategy_text'] = text_value
        for key in ('cost_strategy_points', 'repair_steps'):
            rows = self._string_list(task_payload.get(key), max_items=8)
            if (
                rows
                and not any(self._looks_like_reasoning_text(item) for item in rows)
                and not any(self._contains_plan_body_forbidden_fault_text(item) for item in rows)
                and not any(self._contains_cost_strategy_forbidden_text(item) for item in rows)
                and not (
                    merged.get('proposal_key') == 'B_lowest_cost'
                    and any(self._violates_lowest_cost_repair_scope(item) for item in rows)
                )
            ):
                task_content[key] = rows
                if key == 'cost_strategy_points':
                    task_content['repair_steps'] = rows
                    merged['cost_strategy_points'] = rows
                    merged['repair_action_points'] = rows
        merged['task_content'] = task_content
        risk_rows = []
        for item in payload.get('risk_control') or []:
            if isinstance(item, dict):
                risk = self._clean_llm_text(item.get('risk'), max_length=120)
                control = self._clean_llm_text(item.get('control_measure'), max_length=180)
                if risk and control and not self._looks_like_reasoning_text(f'{risk} {control}'):
                    risk_rows.append({'risk': risk, 'control_measure': control})
        if risk_rows:
            merged['risk_control'] = risk_rows
        allowed_codes = {str(item.get('spare_code') or '') for item in merged.get('spares') or []}
        extra_flags = self._string_list(payload.get('review_flags'), max_items=12)
        for item in payload.get('spares') or []:
            if isinstance(item, dict):
                code = str(item.get('spare_code') or item.get('code') or '').strip()
                if code and code not in allowed_codes:
                    extra_flags.append(f'LLM 输出了未在已匹配物料清单中的物料 {code}，已忽略。')
        selection_reason = self._clean_llm_text(payload.get('selection_reason'), max_length=220)
        if selection_reason and not self._looks_like_reasoning_text(selection_reason):
            merged['selection_reason'] = selection_reason
        review_flags = [*merged.get('review_flags', []), *extra_flags]
        seen: set[str] = set()
        merged['review_flags'] = [item for item in review_flags if item and not (item in seen or seen.add(item))]
        merged['llm_fact_guard_applied'] = True
        return merged

    def _render_proposal_engineering_text(self, proposal_engineering: dict[str, Any], *, fallback: str) -> str:
        task = proposal_engineering.get('task_content') if isinstance(proposal_engineering.get('task_content'), dict) else {}
        facts = proposal_engineering.get('dispatch_facts') if isinstance(proposal_engineering.get('dispatch_facts'), dict) else {}
        engineer_cost = proposal_engineering.get('engineer_cost_breakdown') if isinstance(proposal_engineering.get('engineer_cost_breakdown'), dict) else {}
        material_cost = proposal_engineering.get('material_cost_breakdown') if isinstance(proposal_engineering.get('material_cost_breakdown'), dict) else {}
        quote = proposal_engineering.get('quote_breakdown') if isinstance(proposal_engineering.get('quote_breakdown'), dict) else {}
        if not task:
            return fallback

        def render_rows(title: str, rows: Any) -> str:
            values = self._string_list(rows, max_items=10)
            if not values:
                return ''
            return f"{title}：" + "；".join(values)

        material_text = self._spare_summary({item.get('spare_code'): {
            'name': item.get('name'),
            'new_code': item.get('new_code'),
            'quantity': item.get('quantity'),
            'warehouse_info': item.get('warehouse'),
            'price_missing': item.get('price_status') != 'priced',
            'code_map_missing': item.get('code_map_missing'),
            'pricing_info': {'total_price': item.get('total_price')},
        } for item in proposal_engineering.get('spares') or [] if item.get('spare_code')}) if proposal_engineering.get('spares') else '未形成自动物料清单'
        schedule_text = f"{facts.get('scheduled_date') or '待确认日期'} {facts.get('schedule_window') or '待确认时段'}".strip()
        engineer_cost_text = (
            f"大工到矿距离成本：{engineer_cost.get('distance_status') or '待补充'}；"
            f"大工时间成本：{engineer_cost.get('time_cost_status') or '待补充'}；"
            "暂不进入最终报价。"
        )
        material_distance_text = (
            f"物料/服务仓到矿参考距离：{self._format_metric(material_cost.get('reference_distance_km'), 'km')}；"
            f"上门服务费：{self._format_metric(material_cost.get('onsite_service_fee'))}；"
            f"超距费：{self._format_metric(material_cost.get('distance_surcharge'))}；"
            f"距离收费合计：{self._format_metric(material_cost.get('travel_fee'))}；"
            f"物料到矿时间成本：{material_cost.get('time_cost_status') or '待补充'}。"
        )
        quote_text = (
            f"物料/安装报价：{self._format_metric(quote.get('material_install_quote'))}；"
            f"上门服务费：{self._format_metric(quote.get('onsite_service_fee'))}；"
            f"超距费：{self._format_metric(quote.get('distance_surcharge'))}；"
            f"最终报价：{self._format_metric(quote.get('total_quote'))}；"
            f"预计毛利：{self._format_metric(quote.get('total_profit'))}。"
        )
        strategy_text = (
            task.get('cost_strategy_text')
            or proposal_engineering.get('cost_strategy_text')
            or ''
        )
        strategy_points = (
            task.get('cost_strategy_points')
            or proposal_engineering.get('cost_strategy_points')
            or task.get('repair_steps')
            or proposal_engineering.get('repair_action_points')
        )
        if not strategy_text:
            strategy_text = '；'.join(self._string_list(strategy_points, max_items=3))
        lines = [
            f"分配大工与时段：大工{facts.get('staff') or '待分配'}；时段{schedule_text}；出工站点{facts.get('station') or '待确认'}。",
            f"维修方案：{strategy_text}",
            f"所需物料：{material_text}；服务仓：{facts.get('service_warehouse') or '待确认仓库'}。",
            f"距离/时间成本：{engineer_cost_text}{material_distance_text}",
            f"最终报价：{quote_text}",
        ]
        flags = [
            item
            for item in self._string_list(proposal_engineering.get('review_flags'), max_items=8)
            if not item.startswith('LLM 输出')
        ]
        if flags:
            lines.append('复核提示：' + '；'.join(flags))
        return '\n'.join(line for line in lines if line).strip() or fallback

    def _deterministic_task_content(
        self,
        *,
        label: str,
        proposal_name: str,
        confirmed_issue: Any,
        repair_plan: Any,
        spare_summary: str,
        station: Any,
        dispatch_station: Any,
        distance: Any,
        total_cost: Any,
        total_revenue: Any,
        total_profit: Any,
        onsite_service_fee: Any,
        distance_surcharge: Any,
        travel_fee: Any,
        material_price_status: Any,
        response_days: Any,
        scheduled_at: str,
        engineer_name: str,
        business_snapshot: dict[str, Any],
    ) -> str:
        price_text = '价格待补' if material_price_status == 'price_pending' else self._format_metric(total_cost)
        revenue_text = '价格待补' if material_price_status == 'price_pending' else self._format_metric(total_revenue)
        profit_text = '价格待补' if material_price_status == 'price_pending' else self._format_metric(total_profit)
        onsite_fee_text = '价格待补' if material_price_status == 'price_pending' else self._format_metric(onsite_service_fee)
        surcharge_text = '价格待补' if material_price_status == 'price_pending' else self._format_metric(distance_surcharge)
        travel_fee_text = '价格待补' if material_price_status == 'price_pending' else self._format_metric(travel_fee)
        strategy_text = self._cost_strategy_text(
            label=label,
            proposal_name=proposal_name,
            repair_plan=repair_plan,
            spare_summary=spare_summary,
        )
        return '\n'.join(
            [
                f'分配大工与时段：大工{engineer_name or "待分配"}；时段{scheduled_at or "待确认时间窗"}；出工站点{dispatch_station}。',
                f'维修方案：{strategy_text}',
                f'所需物料：{spare_summary}；服务仓：{station}。',
                f'距离/时间成本：大工到矿距离成本：待补充大工到矿距离表；大工时间成本：待补充大工时间成本表；暂不进入最终报价。物料/服务仓到矿参考距离：{self._format_metric(distance, "km")}；物料到矿时间成本：待补充物料到矿时间成本表；上门服务费{onsite_fee_text}；超距费{surcharge_text}；距离收费合计{travel_fee_text}。',
                f'最终报价：物料/安装报价{self._format_metric(total_revenue - travel_fee) if isinstance(total_revenue, (int, float)) and isinstance(travel_fee, (int, float)) and material_price_status != "price_pending" else "价格待补"}；上门服务费{onsite_fee_text}；超距费{surcharge_text}；最终报价{revenue_text}；预计毛利{profit_text}。',
            ]
        )

    def _manual_plan(self, plan_code: str, result: dict[str, Any], reason: str) -> dict[str, Any]:
        """Create a reviewable placeholder plan for human-fallback situations.

        The placeholder is intentionally verbose: it is often the only plan the
        dispatcher sees when automation stops, so it carries structured manual
        reasons, processor errors, warnings, and unknown spares in one place.
        """

        analysis = result.get('analysis') or result.get('human_fallback') or {}
        fallback = result.get('human_fallback') or {}
        errors = result.get('errors') or []
        first_error = errors[0] if errors and isinstance(errors[0], dict) else {}
        spare_unknown = fallback.get('spare_unknown') or fallback.get('spare_unknow') or {}
        manual_reasons = self._manual_review_reason_lines(result, analysis, fallback, first_error)
        warnings = [str(item) for item in result.get('warnings') or [] if str(item).strip()]
        task_lines = [
            reason,
            f"故障确认：{analysis.get('confirmed_issue') or '待人工确认'}",
            f"维修结论：{analysis.get('repair_plan') or '待调度员确认物料与工程师'}",
        ]
        task_lines.extend(manual_reasons)
        task_lines.extend(f"兜底警告：{warning}" for warning in warnings)
        if first_error:
            task_lines.append(f"处理器错误：{first_error.get('user_message') or first_error.get('message') or first_error.get('code')}")
        if spare_unknown:
            task_lines.append(f"未知物料：{self._spare_summary(spare_unknown)}")
        base_plan = {
            'plan_code': plan_code,
            'title': f'方案{plan_code}：人工确认后派工',
            'summary': reason,
            'engineer_name': '待分配',
            'engineer_wecom_userid': '',
            'scheduled_at': '',
            'task_content': '\n'.join(task_lines),
            'delta_fallback': fallback,
            'delta_result_status': result.get('status'),
        }
        return base_plan | self._llm_manual_plan_text_overrides(
            plan_code=plan_code,
            reason=reason,
            manual_reasons=manual_reasons,
            analysis=analysis,
            fallback=fallback,
            first_error=first_error,
            base_task_content=base_plan['task_content'],
        )

    @staticmethod
    def _manual_review_reason_lines(
        result: dict[str, Any],
        analysis: dict[str, Any],
        fallback: dict[str, Any],
        first_error: dict[str, Any],
    ) -> list[str]:
        """Render structured manual-review reasons into compact plan lines."""

        raw_reasons: list[Any] = []
        for payload in (fallback, analysis):
            if isinstance(payload, dict):
                raw_reasons.extend(payload.get('manual_review_reasons') or [])
        details = first_error.get('details') if isinstance(first_error, dict) else {}
        if isinstance(details, dict):
            raw_reasons.extend(details.get('manual_review_reasons') or [])
        if not raw_reasons and first_error:
            raw_reasons.append(
                {
                    'code': first_error.get('code') or 'PROCESSOR_ERROR',
                    'message': first_error.get('user_message') or first_error.get('message') or '处理器返回人工审核型错误',
                }
            )

        lines: list[str] = []
        seen: set[str] = set()
        for reason in raw_reasons:
            if isinstance(reason, dict):
                code = str(reason.get('code') or 'MANUAL_REVIEW')
                message = str(reason.get('message') or reason.get('user_message') or reason.get('reason') or '').strip()
                line = DeltaPlanGenerator._human_readable_manual_reason(code, message)
            else:
                line = f"需要人工确认：{reason}"
            if line not in seen:
                lines.append(line)
                seen.add(line)
        return lines

    @staticmethod
    def _human_readable_manual_reason(code: str, message: str) -> str:
        """Render one manual-review reason for dispatchers."""

        label_by_code = {
            'SPARE_UNKNOWN': '物料未能自动确认，请调度员核对候选物料、编码和数量。',
            'MATERIAL_CODE_MAP_MISSING': '物料编码映射缺失，请补充或确认一料多码关系。',
            'MATERIAL_MATCH_AMBIGUOUS': '存在多个相似物料候选，请调度员人工选择最合适的物料。',
            'MATERIAL_EVIDENCE_REVIEW_REQUIRED': '历史案例里有物料证据，但系统无法安全自动下单，请人工确认。',
            'SPARE_STOCK_PENDING': '备件库存不足或库存地不满足派工要求，请确认调拨或等待补货。',
            'SENIOR_CANDIDATE_NOT_FOUND': '未找到匹配技能的大工，请人工指定工程师。',
            'SENIOR_CANDIDATE_UNAVAILABLE': '候选工程师缺少可派工时间，请人工确认排班。',
            'VEHICLE_NOT_FOUND': '未找到车辆档案，请核对车牌或补充一车一档。',
            'CUSTOMER_NOT_FOUND': '未找到客户档案，请核对车辆所属客户。',
            'PARTS_SHEET_NOT_FOUND': '未找到车型对应物料表，请确认车型和售后物料出库数据。',
            'PROCESSOR_ERROR': '处理器返回异常，请调度员根据详情转人工处理。',
            'DATA_QUALITY_WARNING': '参考数据存在质量提示，请调度员确认后再派工。',
            'MANUAL_REVIEW': '该请求需要人工确认。',
        }
        label = label_by_code.get(code, '该请求需要人工确认。')
        if message:
            return f"{label} 参考信息：{message}"
        return label

    def _llm_client_for_text(self) -> Any | None:
        """Build the configured LLM client for display text optimization."""

        llm = self.settings.delta_processor.llm
        if llm.provider != 'openai_compatible' or not llm.base_url or not llm.api_key:
            return None
        if self._text_llm_client is None:
            self._text_llm_client = create_llm_client(
                LLMSettings(
                    provider=llm.provider,
                    model=llm.model,
                    base_url=llm.base_url,
                    api_key=llm.api_key,
                    timeout_seconds=min(float(llm.timeout_seconds or 60), 30.0),
                    max_tokens=700,
                    temperature=0.2,
                    max_retries=1,
                )
            )
        return self._text_llm_client

    @staticmethod
    def _clean_llm_text(value: Any, *, max_length: int) -> str:
        """Return a bounded plain string from an LLM field."""

        text = str(value or '').strip()
        if not text:
            return ''
        return text[:max_length]

    @staticmethod
    def _remove_candidate_source_lines(value: str) -> str:
        """Hide internal proposal-source wording from dispatcher-facing plans."""

        return '\n'.join(
            line
            for line in str(value or '').splitlines()
            if '候选来源' not in line and 'candidate source' not in line.lower()
        ).strip()

    @staticmethod
    def _looks_like_reasoning_text(value: str) -> bool:
        markers = (
            '思考过程',
            '推理过程',
            '模型分析',
            '我的分析',
            '我的思路',
            '首先我',
            '我会先',
            'chain of thought',
            'reasoning',
        )
        lowered = value.lower()
        return any(marker.lower() in lowered for marker in markers)

    @staticmethod
    def _contains_plan_body_forbidden_fault_text(value: str) -> bool:
        markers = ('故障确认', '故障原因', '原因分析', '故障表现', '故障现象')
        return any(marker in str(value or '') for marker in markers)

    @staticmethod
    def _contains_cost_strategy_forbidden_text(value: str) -> bool:
        markers = (
            '安全隔离',
            '现场诊断',
            '诊断',
            '诊断步骤',
            '拆检',
            '拆检步骤',
            '静态检查',
            '静态测试',
            '低速',
            '低速试车',
            '负载测试',
            '循环验证',
            '实车',
            '测试',
            '验收',
            '测试验收',
            '交付要求',
            '回填',
            '验收回填',
            '中工',
            '建议',
            '优先',
            '可以',
            '方案出发点',
            '出发点',
            '推荐理由',
            'junior',
        )
        text = str(value or '')
        lowered = text.lower()
        return any(marker.lower() in lowered for marker in markers)

    def _complete_text_json(
        self,
        *,
        task: str,
        user_payload: dict[str, Any],
        response_schema: dict[str, Any],
        system_prompt: str | None = None,
    ) -> dict[str, Any]:
        """Run a best-effort JSON LLM call for dispatcher-facing wording."""

        client = self._llm_client_for_text()
        if client is None:
            return {}
        try:
            response = client.complete_json(
                LLMRequest(
                    task=task,
                    system_prompt=system_prompt or (
                        '你是矿用防爆电动车售后调度助手。只优化给调度员看的中文文案，'
                        '不得改变工程师、时间、物料、成本、利润、状态等事实字段；不得输出候选来源字段。'
                        '输出必须是 JSON object，语言简洁、可执行、适合工单审核。'
                    ),
                    user_payload=user_payload,
                    response_schema=response_schema,
                )
            )
            return response.content if isinstance(response.content, dict) else {}
        except Exception:
            return {}

    def _llm_plan_text_overrides(
        self,
        *,
        plan_code: str,
        label: str,
        proposal_name: str,
        proposal: dict[str, Any],
        analysis: dict[str, Any],
        business_snapshot: dict[str, Any],
        proposal_engineering: dict[str, Any],
        base_summary: str,
        base_task_content: str,
        selected: bool,
    ) -> dict[str, str]:
        """Optimize completed candidate-plan wording without changing facts."""

        payload = self._complete_text_json(
            task='repair_plan_text_optimization',
            user_payload={
                'plan_code': plan_code,
                'strategy_label': label,
                'proposal_name': proposal_name,
                'is_recommended': selected,
                'confirmed_issue': analysis.get('confirmed_issue') or '',
                'repair_plan': analysis.get('repair_plan') or '',
                'proposal': proposal,
                'business_snapshot': business_snapshot,
                'proposal_engineering': proposal_engineering,
                'base_summary': base_summary,
                'base_task_content': base_task_content,
                'requirements': [
                    'title 必须保留方案字母和策略含义',
                    'summary 用一句话说明该方案的取舍',
                    'task_content 必须按“分配大工与时段、维修方案、所需物料、距离/时间成本、最终报价”表达；不得输出候选来源字段、方案出发点或推荐理由段落',
                    '故障表现、故障确认、故障原因、原因分析只在处理器结果区域展示，task_content 不得重复这些内容',
                    'A 方案表达最快恢复、可用新件或总成、成本较高但减少停机；B 方案表达最低成本、小件/少物料/无物料修复，不能直接写总成更换；C 方案保持矿区负责人直接维修',
                    '必须使用 proposal 中本方案自己的物料+工时成本、报价、毛利、矿点参考距离、出工站点，不得复用其他方案数据',
                    '服务仓来自物料仓库或客户默认仓库，不得把工程师上次任务地点写成服务仓',
                    '矿点参考距离来自客户档案，可用于展示上门服务费和超距费，不得写成实时驾车距离',
                    '不得输出详细维修步骤、现场诊断、测试验收、交付要求、中工、思考过程、推理过程、模型分析过程或内部判断链路',
                ],
            },
            response_schema={
                'type': 'object',
                'properties': {
                    'title': {'type': 'string'},
                    'summary': {'type': 'string'},
                    'task_content': {'type': 'string'},
                },
                'required': ['title', 'summary', 'task_content'],
            },
        )
        title = self._clean_llm_text(payload.get('title'), max_length=80)
        summary = self._clean_llm_text(payload.get('summary'), max_length=220)
        task_content = self._remove_candidate_source_lines(self._clean_llm_text(payload.get('task_content'), max_length=1800))
        overrides: dict[str, str] = {}
        expected_prefix = f'方案{plan_code}'
        if title and title.startswith(expected_prefix) and not self._looks_like_reasoning_text(title):
            overrides['title'] = title
        if summary and not self._looks_like_reasoning_text(summary):
            overrides['summary'] = summary
        # Keep the main plan body deterministic. LLM wording is useful for
        # short title/summary polish, but it can drift into formal language or
        # detailed repair steps; the body must stay as plain cost strategy text.
        if overrides:
            overrides['llm_text_optimized'] = True  # type: ignore[assignment]
        return overrides

    def _llm_manual_plan_text_overrides(
        self,
        *,
        plan_code: str,
        reason: str,
        manual_reasons: list[str],
        analysis: dict[str, Any],
        fallback: dict[str, Any],
        first_error: dict[str, Any],
        base_task_content: str,
    ) -> dict[str, Any]:
        """Optimize human-fallback wording into readable dispatcher guidance."""

        payload = self._complete_text_json(
            task='manual_review_reason_optimization',
            user_payload={
                'plan_code': plan_code,
                'reason': reason,
                'manual_reasons': manual_reasons,
                'confirmed_issue': analysis.get('confirmed_issue') or fallback.get('confirmed_issue') or '',
                'repair_plan': analysis.get('repair_plan') or fallback.get('repair_plan') or '',
                'first_error': {
                    'code': first_error.get('code'),
                    'stage': first_error.get('stage'),
                    'message': first_error.get('user_message') or first_error.get('message'),
                },
                'base_task_content': base_task_content,
                'requirements': [
                    'manual_reasons 每条都要是调度员能直接理解的中文动作建议',
                    '不要输出内部字段名、英文错误码堆砌或 JSON 文本',
                    'task_content 要说明为什么转人工、下一步怎么处理',
                ],
            },
            response_schema={
                'type': 'object',
                'properties': {
                    'title': {'type': 'string'},
                    'summary': {'type': 'string'},
                    'task_content': {'type': 'string'},
                    'manual_reasons': {'type': 'array', 'items': {'type': 'string'}},
                },
                'required': ['title', 'summary', 'task_content', 'manual_reasons'],
            },
        )
        title = self._clean_llm_text(payload.get('title'), max_length=90)
        summary = self._clean_llm_text(payload.get('summary'), max_length=240)
        task_content = self._clean_llm_text(payload.get('task_content'), max_length=1400)
        optimized_reasons = [
            self._clean_llm_text(item, max_length=240)
            for item in (payload.get('manual_reasons') or [])
            if self._clean_llm_text(item, max_length=240)
        ]
        overrides: dict[str, Any] = {}
        if title:
            overrides['title'] = title
        if summary:
            overrides['summary'] = summary
        if task_content:
            overrides['task_content'] = task_content
        if optimized_reasons:
            overrides['manual_review_reasons_readable'] = optimized_reasons
        if overrides:
            overrides['llm_text_optimized'] = True
        return overrides

    @staticmethod
    def _scheduled_at(proposal: dict[str, Any]) -> str:
        """Normalize proposal date/time into the existing string field."""

        if proposal.get('scheduled_at'):
            scheduled_date, schedule_window = parse_scheduled_at(str(proposal['scheduled_at']))
            if scheduled_date and schedule_window:
                return build_scheduled_at(scheduled_date, schedule_window)
        if proposal.get('scheduled_date'):
            return build_scheduled_at(str(proposal['scheduled_date']), '上午')
        return ''

    @staticmethod
    def _engineer_from_proposal(proposal: dict[str, Any]) -> tuple[str, str]:
        """Extract engineer identity from the proposal if Delta supplied one."""

        staff = proposal.get('staff')
        if isinstance(staff, dict):
            return str(staff.get('name') or '待分配'), str(staff.get('userid') or staff.get('wecom_userid') or '')
        if staff:
            return str(staff), ''
        return '待分配', ''

    def _normalize_engineer_assignment(self, engineer_name: str, engineer_wecom_userid: str) -> tuple[str, str]:
        """Normalize engineer identity against configured internal accounts."""

        normalized_name = (engineer_name or '').strip()
        normalized_userid = (engineer_wecom_userid or '').strip()
        if normalized_userid:
            matched_person = find_internal_user(self.settings, normalized_userid)
            if matched_person and matched_person.has_role('engineer'):
                return matched_person.name, matched_person.userid
        matched_by_name = find_internal_user_by_name(self.settings, normalized_name, role='engineer')
        if matched_by_name:
            return matched_by_name.name, matched_by_name.userid
        return normalized_name, normalized_userid

    @staticmethod
    def _material_rows(spares: dict[str, Any]) -> list[dict[str, Any]]:
        """Return structured material rows for plan display and evidence."""

        rows: list[dict[str, Any]] = []
        for code, item in (spares or {}).items():
            if not isinstance(item, dict):
                rows.append({'code': str(code), 'name': str(item), 'quantity': 1, 'price_status': 'price_pending'})
                continue
            pricing = item.get('pricing_info') if isinstance(item.get('pricing_info'), dict) else {}
            quantity = item.get('quantity') or 1
            price_missing = bool(item.get('price_missing') or pricing.get('price_missing'))
            rows.append(
                {
                    'code': code,
                    'name': item.get('new_name') or item.get('name') or code,
                    'quantity': quantity,
                    'warehouse': item.get('warehouse_info') or item.get('warehouse') or '待确认仓库',
                    'unit_cost': pricing.get('unit_cost'),
                    'labor_cost': pricing.get('labor_cost'),
                    'total_price': pricing.get('total_price'),
                    'price_status': 'price_pending' if price_missing else 'priced',
                    'code_map_missing': bool(item.get('code_map_missing')),
                    'review_required': bool(item.get('review_required') or item.get('code_map_missing') or price_missing),
                    'review_note': item.get('review_note') or item.get('pricing_warning') or '',
                    'match_evidence': item.get('match_evidence') or {},
                }
            )
        return rows

    @staticmethod
    def _spare_summary(spares: dict[str, Any]) -> str:
        """Render a compact spare list for dispatcher-facing plan text."""

        if not spares:
            return '未形成自动物料清单'
        rows: list[str] = []
        for code, item in spares.items():
            if isinstance(item, dict):
                name = item.get('new_name') or item.get('name') or code
                quantity = item.get('quantity') or 1
                warehouse = item.get('warehouse_info') or item.get('warehouse') or '待确认仓库'
                pricing = item.get('pricing_info') if isinstance(item.get('pricing_info'), dict) else {}
                price_text = '价格待补' if item.get('price_missing') or pricing.get('price_missing') else f"报价{pricing.get('total_price', '待确认')}"
                review_text = '，一料多码待复核' if item.get('code_map_missing') else ''
                rows.append(f"{name}({code}) x{quantity} @ {warehouse}，{price_text}{review_text}")
            else:
                rows.append(str(code))
        return '；'.join(rows)
