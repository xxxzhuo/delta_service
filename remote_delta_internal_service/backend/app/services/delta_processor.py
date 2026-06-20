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
from typing import Any

from app.core.config import Settings
from app.services.delta_reference_data import DeltaReferenceDataService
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
        request_date = str(created_at or datetime.utcnow().date().isoformat())[:10]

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
        return DeltaGenerationResult(
            status=status,
            plans=self._plans_from_result(status, result_payload, snapshot),
            result=result_payload,
        )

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
            config=DeltaWorkflowConfig(travel_cost_per_km=self.settings.delta_processor.proposal_policy.travel_cost_per_km),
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
            proposal = proposal_lookup.get(proposal_name) or {}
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
            plan['summary'] = f"{plan.get('summary') or label}；物料需人工确认"
            plan['task_content'] = (
                f"{plan.get('task_content') or ''}\n"
                f"人工确认事项：{reason_text}\n"
                "说明：本方案先给出工程师和时间候选，物料清单需调度员确认后再下发工单。"
            ).strip()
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
            'best_value': '性价比最高方案',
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
        engineer_name, engineer_userid = self._engineer_from_proposal(proposal)
        if not engineer_userid and engineer_name:
            engineer_userid = snapshot.engineer_userids.get(engineer_name, '')
        engineer_name, engineer_userid = self._normalize_engineer_assignment(engineer_name, engineer_userid)
        station = proposal.get('station') or order.get('proposal', {}).get('station') or '待确认仓库'
        spare_summary = self._spare_summary(analysis.get('spare_required') or order.get('spare_required') or {})
        repair_plan = analysis.get('repair_plan') or order.get('repair_plan') or '请根据现场情况确认维修方案'
        confirmed_issue = analysis.get('confirmed_issue') or order.get('confirmed_issue') or '待确认故障'
        summary_parts = [
            f"仓库：{station}",
            f"预计成本：{proposal.get('total_cost', '待确认')}",
            f"预计利润：{proposal.get('total_profit', '待确认')}",
        ]
        if selected:
            summary_parts.insert(0, 'Delta 推荐')
        task_content = '\n'.join(
            [
                f"故障确认：{confirmed_issue}",
                f"维修方案：{repair_plan}",
                f"备件/仓库：{spare_summary}",
                f"候选来源：{proposal_name}",
            ]
        )
        return {
            'plan_code': plan_code,
            'title': f'方案{plan_code}：{label}',
            'summary': '；'.join(str(part) for part in summary_parts),
            'engineer_name': engineer_name,
            'engineer_wecom_userid': engineer_userid,
            'scheduled_at': scheduled_at,
            'task_content': task_content,
            'delta_proposal_name': proposal_name,
            'delta_proposal': proposal,
            'delta_order': order,
        } | self._llm_plan_text_overrides(
            plan_code=plan_code,
            label=label,
            proposal_name=proposal_name,
            proposal=proposal,
            analysis=analysis,
            base_summary='；'.join(str(part) for part in summary_parts),
            base_task_content=task_content,
            selected=selected,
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
            f"维修建议：{analysis.get('repair_plan') or '请调度员确认物料与工程师'}",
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

    def _complete_text_json(self, *, task: str, user_payload: dict[str, Any], response_schema: dict[str, Any]) -> dict[str, Any]:
        """Run a best-effort JSON LLM call for dispatcher-facing wording."""

        client = self._llm_client_for_text()
        if client is None:
            return {}
        try:
            response = client.complete_json(
                LLMRequest(
                    task=task,
                    system_prompt=(
                        '你是矿用防爆电动车售后调度助手。只优化给调度员看的中文文案，'
                        '不得改变工程师、时间、物料、成本、利润、状态和候选来源等事实字段。'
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
                'base_summary': base_summary,
                'base_task_content': base_task_content,
                'requirements': [
                    'title 必须保留方案字母和策略含义',
                    'summary 用一句话说明该方案的取舍',
                    'task_content 保留故障确认、维修方案、备件/仓库、候选来源四类信息',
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
        task_content = self._clean_llm_text(payload.get('task_content'), max_length=1200)
        overrides: dict[str, str] = {}
        if title:
            overrides['title'] = title
        if summary:
            overrides['summary'] = summary
        if task_content:
            overrides['task_content'] = task_content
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
            return str(proposal['scheduled_at'])
        if proposal.get('scheduled_date'):
            return f"{proposal['scheduled_date']} 09:00:00"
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
            matched_person = self.settings.security.find_person(normalized_userid)
            if matched_person and matched_person.has_role('engineer'):
                return matched_person.name, matched_person.userid
        matched_by_name = self.settings.security.find_user_by_name(normalized_name, role='engineer')
        if matched_by_name:
            return matched_by_name.name, matched_by_name.userid
        return normalized_name, normalized_userid

    @staticmethod
    def _spare_summary(spares: dict[str, Any]) -> str:
        """Render a compact spare list for dispatcher-facing plan text."""

        if not spares:
            return '无自动匹配备件'
        rows: list[str] = []
        for code, item in spares.items():
            if isinstance(item, dict):
                name = item.get('new_name') or item.get('name') or code
                quantity = item.get('quantity') or 1
                warehouse = item.get('warehouse') or '待确认仓库'
                rows.append(f"{name}({code}) x{quantity} @ {warehouse}")
            else:
                rows.append(str(code))
        return '；'.join(rows)
