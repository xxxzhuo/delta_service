"""Display-model builders for Delta processor results.

The raw `delta_customer_request` payload is intentionally rich and audit-friendly,
but browser clients should not need to understand every internal field. This
module converts the persisted processor result into two stable views:

* `processing_view` for internal Ops pages, including sections and safe actions.
* `customer_progress` for mini-program/customer-web pages, hiding internal costs,
  errors, and matching details.
"""

from __future__ import annotations

from typing import Any


def _first_error(errors: list[Any]) -> dict[str, Any]:
    """Return the first structured error as a dict with safe defaults."""

    if not errors:
        return {}
    first = errors[0]
    return first if isinstance(first, dict) else {'message': str(first)}


def _spare_rows(spares: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert spare dictionaries into display rows."""

    rows: list[dict[str, Any]] = []
    for code, item in (spares or {}).items():
        if isinstance(item, dict):
            rows.append(
                {
                    'code': item.get('new_code') or item.get('spare_code') or code,
                    'name': item.get('new_name') or item.get('name') or code,
                    'quantity': item.get('quantity') or 1,
                    'warehouse': item.get('warehouse') or '待确认',
                    'raw_code': code,
                }
            )
        else:
            rows.append({'code': str(code), 'name': str(item), 'quantity': 1, 'warehouse': '待确认', 'raw_code': str(code)})
    return rows


def _proposal_rows(proposals: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert all Delta proposal dicts into compact, de-duplicated Ops rows."""

    label_by_key = {
        'cost_optimized': '最低成本',
        'fastest_response': '时间最短',
        'fatest_response': '时间最短',
        'best_value': '性价比最高',
    }
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for key in ('fastest_response', 'fatest_response', 'cost_optimized', 'best_value'):
        proposal = proposals.get(key)
        if not isinstance(proposal, dict):
            continue
        alias_group = 'fastest_response' if key in {'fastest_response', 'fatest_response'} else key
        if alias_group in seen:
            continue
        rows.append(
            {
                'key': key,
                'label': label_by_key[key],
                'station': proposal.get('station') or '待确认',
                'scheduled_date': proposal.get('scheduled_date') or '',
                'staff': proposal.get('staff') or '待分配',
                'distance': proposal.get('distance'),
                'distance_warning': proposal.get('distance_warning') or '',
                'total_cost': proposal.get('total_cost'),
                'total_profit': proposal.get('total_profit'),
            }
        )
        seen.add(alias_group)
    return rows


def _similar_case_rows(similar_cases: list[Any]) -> list[dict[str, Any]]:
    """Convert Delta top-history summaries into compact Ops evidence rows."""

    rows: list[dict[str, Any]] = []
    for item in similar_cases[:3]:
        if not isinstance(item, dict):
            continue
        material_parts = []
        for spare in item.get('spares') or []:
            if not isinstance(spare, dict):
                continue
            name = spare.get('name') or spare.get('code') or '未命名物料'
            code = f"({spare.get('code')})" if spare.get('code') else ''
            quantity = spare.get('quantity') or 0
            material_parts.append(f"{name}{code} x{quantity}")
        rows.append(
            {
                '申请单号': item.get('request_id') or '未记录',
                '问题类型': item.get('issue_type') or '未分类',
                '历史配料': '；'.join(material_parts) if material_parts else '无历史配料',
            }
        )
    return rows


def _history_evidence_summary_rows(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """Render supporting, weak, and conflicting evidence as separate Ops rows."""

    bucket_labels = {
        'supporting_cases': '支持案例',
        'weak_cases': '弱相关案例',
        'conflicting_cases': '冲突案例',
    }
    rows: list[dict[str, Any]] = []
    for bucket in ('supporting_cases', 'weak_cases', 'conflicting_cases'):
        for item in summary.get(bucket) or []:
            if not isinstance(item, dict):
                continue
            material_parts = []
            for spare in item.get('spares') or []:
                if not isinstance(spare, dict):
                    continue
                name = spare.get('name') or spare.get('code') or '未命名物料'
                code = f"({spare.get('code')})" if spare.get('code') else ''
                material_parts.append(f"{name}{code} x{spare.get('quantity') or 0}")
            rows.append(
                {
                    '证据类型': bucket_labels[bucket],
                    '申请单号': item.get('request_id') or '未记录',
                    '问题类型': item.get('issue_type') or '未分类',
                    '相似度': item.get('similarity'),
                    '历史配料': '；'.join(material_parts) if material_parts else '无历史配料',
                }
            )
    return rows


def _material_match_review_rows(review_rows: list[Any]) -> list[dict[str, Any]]:
    """Convert Delta material-match diagnostics into Ops display rows.

    These rows intentionally preserve both the historical evidence and the
    current vehicle-sheet candidate.  That distinction is the guardrail that
    lets dispatchers resolve model-mismatch and code-map-gap cases without
    trusting an opaque "unknown material" label.
    """

    rows: list[dict[str, Any]] = []
    status_labels = {
        'matched_ready': '已匹配',
        'matched_code_map_missing': '一料多码缺失',
        'ambiguous_candidates': '多候选待确认',
        'no_reliable_match': '未可靠匹配',
    }
    for item in review_rows or []:
        if not isinstance(item, dict):
            continue
        selected = item.get('selected_candidate') if isinstance(item.get('selected_candidate'), dict) else {}
        llm_review = item.get('llm_candidate_review') if isinstance(item.get('llm_candidate_review'), dict) else {}
        llm_candidate = llm_review.get('recommended_candidate') if isinstance(llm_review.get('recommended_candidate'), dict) else {}
        candidates = []
        candidate_rows = []
        for candidate in item.get('candidates') or []:
            if not isinstance(candidate, dict):
                continue
            name = candidate.get('parts_name') or '未命名物料'
            code = candidate.get('parts_code') or '无编码'
            score = candidate.get('score')
            code_map = '有码表' if candidate.get('material_code_found') else '缺码表'
            candidates.append(f"{name}({code}) 分数:{score} {code_map}")
            candidate_rows.append(
                {
                    'name': name,
                    'code': code,
                    'score': score,
                    'code_map': '已找到' if candidate.get('material_code_found') else '缺失',
                }
            )
        rows.append(
            {
                '历史物料': item.get('history_name') or '未记录',
                '历史编码': item.get('history_code') or '未记录',
                '匹配状态': status_labels.get(str(item.get('status') or ''), item.get('status') or '待确认'),
                '当前车型表命中': selected.get('parts_name') or '未命中',
                '当前物料编码': selected.get('parts_code') or '未命中',
                'LLM推荐物料': llm_candidate.get('parts_name') or '',
                'LLM推荐编码': llm_candidate.get('parts_code') or '',
                'LLM建议': llm_review.get('reason') or '',
                '一料多码': '已找到' if selected.get('material_code_found') else '缺失',
                '原因': item.get('reason') or '待确认',
                '候选项': '；'.join(candidates) if candidates else '无候选',
                '候选列表': candidate_rows,
            }
        )
    return rows


def _material_relevance_rows(rows_payload: list[Any]) -> list[dict[str, Any]]:
    """Render row-level historical-material relevance decisions for Ops.

    This sits before current-vehicle material matching.  It explains which
    spares from multi-material history cases were allowed into matching and
    which were excluded as unrelated to the current request.
    """

    decision_labels = {
        'include_exact': '纳入匹配',
        'include_analogical_review': '类比纳入，需人工确认',
        'exclude_unrelated': '排除无关',
        'exclude_alternative': '替代证据，未纳入',
        'review_uncertain': '不确定，需复核',
    }
    rows: list[dict[str, Any]] = []
    for item in rows_payload or []:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                '历史物料': item.get('history_name') or '未记录',
                '历史编码': item.get('history_code') or '未记录',
                '来源申请单': item.get('source_case_id') or '未记录',
                '相关性判断': decision_labels.get(str(item.get('decision') or ''), item.get('decision') or '待确认'),
                '置信度': item.get('confidence'),
                '原因': item.get('reason') or '未记录',
            }
        )
    return rows


def _quality_warning_rows(processing_result: dict[str, Any], *payloads: dict[str, Any]) -> list[dict[str, Any]]:
    """Return non-fatal processor warnings as explicit Ops review rows."""

    warnings: list[Any] = []
    warnings.extend(processing_result.get('warnings') or [])
    for payload in payloads:
        if isinstance(payload, dict):
            warnings.extend(payload.get('quality_warnings') or [])
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for warning in warnings:
        text = str(warning or '').strip()
        if not text or text in seen:
            continue
        rows.append({'label': f'警告 {len(rows) + 1}', 'value': text})
        seen.add(text)
    return rows


def _manual_review_reason_rows(*payloads: dict[str, Any]) -> list[dict[str, Any]]:
    """Render structured manual-review reasons for dispatcher diagnosis.

    Delta result payloads can carry reasons as strings or dictionaries. The
    view normalizes both forms so ops-web can show exactly which data gap or
    matcher ambiguity forced a manual step.
    """

    rows: list[dict[str, Any]] = []
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        for reason in payload.get('manual_review_reasons') or []:
            if isinstance(reason, dict):
                rows.append(
                    {
                        '阶段': reason.get('stage') or 'unknown',
                        '原因码': reason.get('code') or 'MANUAL_REVIEW',
                        '原因': reason.get('message') or reason.get('user_message') or reason.get('reason') or '',
                        '详情': reason.get('details') or {},
                    }
                )
            else:
                rows.append({'阶段': 'unknown', '原因码': 'MANUAL_REVIEW', '原因': str(reason), '详情': {}})
    return rows


def _open_stage_trace_rows(processing_result: dict[str, Any], analysis: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return internal-only rows that explain which open-stage modes ran.

    Delta now exposes three independent open-ended stages: history retrieval,
    issue analysis, and material matching. Ops needs this trace when reviewing
    surprising matches, while customer views must never expose provider/model
    internals.
    """

    candidate_payloads = [
        analysis or {},
        processing_result.get('analysis') if isinstance(processing_result.get('analysis'), dict) else {},
        processing_result.get('human_fallback') if isinstance(processing_result.get('human_fallback'), dict) else {},
        processing_result.get('waiting_spare') if isinstance(processing_result.get('waiting_spare'), dict) else {},
    ]
    trace: dict[str, Any] = {}
    for payload in candidate_payloads:
        maybe_trace = payload.get('open_stage_trace') if isinstance(payload, dict) else None
        if isinstance(maybe_trace, dict) and maybe_trace:
            trace = maybe_trace
            break
    if not trace:
        return []

    label_map = {
        'history_retrieval_mode': '历史检索模式',
        'history_retrieval_provider': '历史检索 Provider',
        'history_similarity_scale': '历史相似度尺度',
        'history_execution_style': '历史执行方式',
        'history_top_k_raw': '历史 Raw Top-K',
        'history_top_k_context': '历史上下文 Top-K',
        'history_supporting_count': '历史支持案例数',
        'history_weak_count': '历史弱相关案例数',
        'history_conflict_count': '历史冲突案例数',
        'history_llm_provider': '历史 LLM Provider',
        'history_llm_model': '历史 LLM 模型',
        'issue_analysis_mode': '故障分析模式',
        'issue_seed_provider': '故障初始分析',
        'issue_refinement_provider': '故障修正 Provider',
        'issue_execution_style': '故障执行方式',
        'issue_context_supporting_count': '故障支持案例数',
        'issue_context_weak_count': '故障弱相关案例数',
        'issue_context_conflict_count': '故障冲突案例数',
        'issue_llm_model': '故障 LLM 模型',
        'material_relevance_mode': '历史物料筛选模式',
        'material_relevance_candidate_count': '历史物料候选行数',
        'material_relevance_selected_count': '历史物料纳入行数',
        'material_relevance_seed_provider': '历史物料初筛',
        'material_relevance_refinement_provider': '历史物料 LLM Provider',
        'material_matching_mode': '物料匹配模式',
        'material_candidate_provider': '物料候选 Provider',
        'material_disambiguation_provider': '物料消歧 Provider',
        'material_execution_style': '物料执行方式',
        'material_review_flag_count': '物料复核标记数',
        'material_llm_model': '物料 LLM 模型',
    }
    ordered_keys = [
        'history_retrieval_mode',
        'history_retrieval_provider',
        'history_similarity_scale',
        'history_execution_style',
        'history_top_k_raw',
        'history_top_k_context',
        'history_supporting_count',
        'history_weak_count',
        'history_conflict_count',
        'history_llm_provider',
        'history_llm_model',
        'issue_analysis_mode',
        'issue_seed_provider',
        'issue_refinement_provider',
        'issue_execution_style',
        'issue_context_supporting_count',
        'issue_context_weak_count',
        'issue_context_conflict_count',
        'issue_llm_model',
        'material_relevance_mode',
        'material_relevance_candidate_count',
        'material_relevance_selected_count',
        'material_relevance_seed_provider',
        'material_relevance_refinement_provider',
        'material_matching_mode',
        'material_candidate_provider',
        'material_disambiguation_provider',
        'material_execution_style',
        'material_review_flag_count',
        'material_llm_model',
    ]
    rows: list[dict[str, Any]] = []
    for key in ordered_keys:
        value = trace.get(key)
        if value not in (None, ''):
            rows.append({'label': label_map[key], 'value': value})
    for key, value in trace.items():
        if key not in label_map and value not in (None, ''):
            rows.append({'label': key, 'value': value})
    return rows


def build_processing_view(processing_result: dict[str, Any] | None) -> dict[str, Any]:
    """Build an internal display view from the latest processor result.

    The returned shape is deliberately plain JSON so both the zero-build Ops UI
    and tests can consume it without code generation. `raw_available` tells Ops
    whether it may reveal the full `processing_result` in a debug foldout.
    """

    if not processing_result:
        return {
            'processor_status': '',
            'display_kind': 'pending_processing',
            'title': '等待处理器运行',
            'summary': '请求已创建，后台 worker 尚未写入处理结果。',
            'operator_next_action': '等待 worker 处理或手动触发 worker。',
            'customer_status_text': '待处理',
            'sections': [],
            'actions': [{'code': 'run_worker', 'label': '运行处理器'}],
            'raw_available': False,
        }

    status = str(processing_result.get('processor_status') or processing_result.get('result', {}).get('status') or '')
    analysis = processing_result.get('analysis') or {}
    result = processing_result.get('result') or {}
    if status == 'completed':
        proposals = analysis.get('proposals') or {}
        material_relevance = _material_relevance_rows(analysis.get('material_relevance_rows') or [])
        sections = [
            {
                'type': 'issue',
                'title': '故障分析',
                'items': [
                    {'label': '确认故障', 'value': analysis.get('confirmed_issue') or '待确认'},
                    {'label': '故障类型', 'value': analysis.get('issue_type') or '待确认'},
                    {'label': '紧急等级', 'value': analysis.get('emergency_grade') or analysis.get('emregency_grade') or '待确认'},
                    {'label': '重要等级', 'value': analysis.get('importance_grade') or '待确认'},
                ],
            },
        ]
        if material_relevance:
            sections.append({'type': 'material_relevance', 'title': '历史物料相关性筛选', 'items': material_relevance})
        sections.extend(
            [
                {'type': 'spares', 'title': '备件与仓库', 'items': _spare_rows(analysis.get('spare_required') or {})},
                {'type': 'proposals', 'title': '候选方案', 'items': _proposal_rows(proposals)},
            ]
        )
        return {
            'processor_status': status,
            'display_kind': 'order_ready',
            'title': 'Delta 已生成候选方案',
            'summary': analysis.get('repair_plan') or '可审核候选方案已生成。',
            'operator_next_action': '请审核候选方案，确认工程师、时间和任务内容后生成工单。',
            'customer_status_text': '待处理',
            'sections': sections,
            'actions': [{'code': 'submit_review', 'label': '提交审核'}],
            'raw_available': False,
        }

    if status == 'human_fallback':
        fallback = processing_result.get('human_fallback') or {}
        spare_unknown = fallback.get('spare_unknown') or fallback.get('spare_unknow') or {}
        material_relevance = _material_relevance_rows(fallback.get('material_relevance_rows') or analysis.get('material_relevance_rows') or [])
        material_review = _material_match_review_rows(fallback.get('spare_match_review') or analysis.get('spare_match_review') or [])
        sections = [
            {
                'type': 'issue',
                'title': '已识别故障',
                'items': [
                    {'label': '确认故障', 'value': fallback.get('confirmed_issue') or analysis.get('confirmed_issue') or '待确认'},
                    {'label': '维修建议', 'value': fallback.get('repair_plan') or analysis.get('repair_plan') or '待确认'},
                ],
            },
        ]
        manual_review_reasons = _manual_review_reason_rows(fallback, analysis)
        if manual_review_reasons:
            sections.append({'type': 'manual_review_reasons', 'title': '人工确认原因', 'items': manual_review_reasons})
        if material_relevance:
            sections.append({'type': 'material_relevance', 'title': '历史物料相关性筛选', 'items': material_relevance})
        if material_review:
            sections.append({'type': 'material_match_review', 'title': '物料匹配明细', 'items': material_review})
        sections.append({'type': 'unknown_spares', 'title': '未知物料', 'items': _spare_rows(spare_unknown)})
        return {
            'processor_status': status,
            'display_kind': 'material_review',
            'title': '需要人工确认物料',
            'summary': '系统无法自动匹配部分物料，不能直接生成 order.json。',
            'operator_next_action': '请确认未知物料，必要时基于人工方案补充工程师、时间和任务内容。',
            'customer_status_text': '待处理，客服将联系您',
            'sections': sections,
            'actions': [
                {'code': 'custom_review', 'label': '人工补充方案'},
                {'code': 'manual_reprocess', 'label': '重新处理'},
            ],
            'raw_available': False,
        }

    if status == 'waiting_spare':
        waiting = processing_result.get('waiting_spare') or {}
        reasons = waiting.get('pending_spare_reasons') or []
        if isinstance(reasons, str):
            reasons = [reasons]
        material_relevance = _material_relevance_rows(waiting.get('material_relevance_rows') or analysis.get('material_relevance_rows') or [])
        sections = [
            {'type': 'pending_reasons', 'title': '缺货原因', 'items': [{'label': f'原因 {index + 1}', 'value': reason} for index, reason in enumerate(reasons)]},
        ]
        manual_review_reasons = _manual_review_reason_rows(waiting, analysis)
        if manual_review_reasons:
            sections.append({'type': 'manual_review_reasons', 'title': '人工确认原因', 'items': manual_review_reasons})
        if material_relevance:
            sections.append({'type': 'material_relevance', 'title': '历史物料相关性筛选', 'items': material_relevance})
        sections.extend(
            [
                {'type': 'spares', 'title': '所需备件', 'items': _spare_rows(waiting.get('spare_required') or analysis.get('spare_required') or {})},
                {
                    'type': 'reprocess',
                    'title': '重新处理计划',
                    'items': [
                        {'label': '上次快照', 'value': processing_result.get('data_snapshot_id') or '未记录'},
                        {'label': '自动重试', 'value': '每日中午库存刷新后'},
                    ],
                },
            ]
        )
        return {
            'processor_status': status,
            'display_kind': 'waiting_spare',
            'title': '备件库存不足',
            'summary': f"预计订料周期：{waiting.get('estimated_reorder_days') or '15-45'} 天。",
            'operator_next_action': '等待库存快照刷新后每日中午自动重新处理，也可手动重新处理。',
            'customer_status_text': '备件准备中',
            'sections': sections,
            'actions': [{'code': 'manual_reprocess', 'label': '手动重新处理'}],
            'raw_available': False,
        }

    errors = processing_result.get('errors') or result.get('errors') or []
    first_error = _first_error(errors)
    retryable = bool(first_error.get('retryable'))
    requires_human = bool(first_error.get('requires_human_review'))
    actions = []
    if retryable:
        actions.append({'code': 'manual_reprocess', 'label': '重试处理'})
    if requires_human:
        actions.append({'code': 'mark_manual_review', 'label': '转人工处理'})
    error_items = [
        {'label': '错误码', 'value': first_error.get('code') or 'UNKNOWN'},
        {'label': '阶段', 'value': first_error.get('stage') or 'unknown'},
        {'label': '可重试', 'value': '是' if retryable else '否'},
        {'label': '需人工', 'value': '是' if requires_human else '否'},
    ]
    if first_error.get('details'):
        error_items.append({'label': '详情', 'value': first_error.get('details')})
    sections = [
        {
            'type': 'error',
            'title': '错误详情',
            'items': error_items,
        }
    ]
    return {
        'processor_status': status or 'failed',
        'display_kind': 'error',
        'title': '处理异常',
        'summary': first_error.get('user_message') or first_error.get('message') or '处理器返回失败。',
        'operator_next_action': '请根据错误类型重试、补充档案或转人工处理。',
        'customer_status_text': '客服将联系您',
        'sections': sections,
        'actions': actions,
        'raw_available': False,
    }


def build_customer_progress(request: dict[str, Any], work_orders: list[dict[str, Any]], processing_view: dict[str, Any]) -> dict[str, Any]:
    """Return a customer-safe progress summary for mini-program/browser pages."""

    work_order = work_orders[0] if work_orders else None
    work_order_status = (work_order or {}).get('status') or ''
    if work_order and work_order_status != 'CANCELLED':
        if work_order_status == 'DONE':
            return {
                'status_text': '已完成',
                'engineer_name': '',
                'scheduled_at': '',
                'completed_at': work_order.get('updated_at') or '',
                'contact_button_text': '有疑问？联系客服',
                'show_contact_button': True,
            }
        return {
            'status_text': '已经派发工单',
            'engineer_name': work_order.get('engineer_name') or '',
            'scheduled_at': work_order.get('scheduled_at') or '',
            'completed_at': '',
            'contact_button_text': '',
            'show_contact_button': False,
        }

    status_text = processing_view.get('customer_status_text') or '待处理'
    if request.get('status') == 'WAITING_SPARE':
        status_text = '备件准备中'
    return {
        'status_text': status_text,
        'engineer_name': '',
        'scheduled_at': '',
        'completed_at': '',
        'contact_button_text': '联系客服',
        'show_contact_button': True,
    }
