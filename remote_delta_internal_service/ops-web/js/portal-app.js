/*
  Browser-side logic for the split internal portals.

  One physical script serves both the dispatcher and administrator entry points.
  The host page sets ``data-portal-role`` so session storage keys, login target
  roles, and privileged UI stay isolated.

  Like the customer portal, this is no-build static HTML. Runtime config is
  discovered by walking upward from the current path so the same files work at
  `/ops`, `/custom_request/ops`, or another namespace with a sibling `api` path.
*/
(function () {
  const PORTAL_ROLE = document.body.getAttribute('data-portal-role') || 'dispatcher';
  if (!['admin', 'dispatcher'].includes(PORTAL_ROLE)) {
    throw new Error(`无效的门户身份：${PORTAL_ROLE}`);
  }

  const TOKEN_KEY = `repair-mvp-token-${PORTAL_ROLE}`;
  const USER_KEY = `repair-mvp-user-${PORTAL_ROLE}`;
  const BUSINESS_TIME_ZONE = 'Asia/Shanghai';
  const BUSINESS_DATE_FORMATTER = new Intl.DateTimeFormat('en-CA', {
    timeZone: BUSINESS_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  });
  const BUSINESS_DATETIME_FORMATTER = new Intl.DateTimeFormat('zh-CN', {
    timeZone: BUSINESS_TIME_ZONE,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });

  const state = {
    runtimeConfig: null,
    token: localStorage.getItem(TOKEN_KEY) || '',
    user: JSON.parse(localStorage.getItem(USER_KEY) || 'null'),
    reviews: [],
    selectedReviewId: null,
    requests: [],
    selectedRequestId: null,
    workOrders: [],
    selectedWorkOrderId: null,
    internalUsers: [],
    notificationMode: null,
    engineerSchedule: null,
    scheduleWeekStart: null,
    scheduleDrag: null,
    scheduleEngineerQuery: '',
    juniorEngineerQuery: '',
    schedulePage: 1,
    schedulePageSize: 8,
  };

  const REQUEST_STATUS_LABELS = {
    SUBMITTED: '已提交',
    PROCESSING: '分析中',
    PENDING_REVIEW: '待调度审核',
    WAITING_SPARE: '备件待确认',
    COMPLETED: '已完成',
    FAILED: '处理失败',
  };

  const WORK_ORDER_STATUS_LABELS = {
    CREATED: '已创建',
    DISPATCHED: '已派发',
    IN_PROGRESS: '处理中',
    DONE: '已完成',
    CANCELLED: '已取消',
  };

  const ROLE_LABELS = {
    admin: '管理员',
    dispatcher: '调度员',
    engineer: '工程师',
  };

  const els = {
    runtimeHint: document.getElementById('runtime-hint'),
    currentUser: document.getElementById('current-user'),
    loginPanel: document.getElementById('login-panel'),
    opsShell: document.getElementById('ops-shell'),
    loginForm: document.getElementById('login-form'),
    logoutBtn: document.getElementById('logout-btn'),
    refreshAll: document.getElementById('refresh-all'),
    notificationModeControl: document.getElementById('notification-mode-control'),
    notificationModeLabel: document.getElementById('notification-mode-label'),
    toggleNotificationMode: document.getElementById('toggle-notification-mode'),
    reviewStatusFilter: document.getElementById('review-status-filter'),
    reviewList: document.getElementById('review-list'),
    reviewDetail: document.getElementById('review-detail'),
    requestStatusFilter: document.getElementById('request-status-filter'),
    requestPhoneFilter: document.getElementById('request-phone-filter'),
    requestList: document.getElementById('request-list'),
    requestDetailModal: document.getElementById('request-detail-modal'),
    requestDetailModalBody: document.getElementById('request-detail-modal-body'),
    closeRequestDetail: document.getElementById('close-request-detail'),
    workOrderStatusFilter: document.getElementById('work-order-status-filter'),
    workOrderEngineerFilter: document.getElementById('work-order-engineer-filter'),
    workOrderList: document.getElementById('work-order-list'),
    workOrderDetail: document.getElementById('work-order-detail'),
    engineerSchedule: document.getElementById('engineer-schedule'),
    loadEngineerSchedule: document.getElementById('load-engineer-schedule'),
  };

  const summaryIds = {
    pending_review_requests: document.getElementById('summary-pending-review'),
    completed_requests: document.getElementById('summary-completed-requests'),
    dispatched_work_orders: document.getElementById('summary-dispatched-work-orders'),
    in_progress_work_orders: document.getElementById('summary-in-progress-work-orders'),
    done_work_orders: document.getElementById('summary-done-work-orders'),
  };

  function runtimeConfigCandidates() {
    const parts = window.location.pathname.split('/').filter(Boolean);
    const candidates = [];
    const portalIndex = parts.findIndex((part) => ['customer', 'ops', 'admin', 'engineer'].includes(part));
    if (portalIndex > 0) {
      const servicePrefix = parts.slice(0, portalIndex).join('/');
      candidates.push(`/${servicePrefix}/api/public/runtime-config`);
    }
    for (let index = parts.length; index >= 0; index -= 1) {
      const prefix = parts.slice(0, index).join('/');
      candidates.push(`${prefix ? `/${prefix}` : ''}/api/public/runtime-config`);
    }
    return unique(candidates);
  }

  function unique(values) {
    return values.filter((value, index) => value && values.indexOf(value) === index);
  }

  async function fetchRuntimeConfig() {
    let lastError = null;
    for (const url of runtimeConfigCandidates()) {
      try {
        const response = await fetch(url);
        if (response.ok) {
          const contentType = response.headers.get('content-type') || '';
          if (contentType.includes('application/json')) {
            return response.json();
          }
          lastError = new Error('运行配置接口返回格式异常');
          continue;
        }
        lastError = new Error('无法加载运行时配置');
      } catch (error) {
        lastError = error;
      }
    }
    throw lastError || new Error('无法加载运行时配置');
  }

  function resolveRequestUrl(url) {
    if (/^https?:\/\//i.test(url)) {
      return url;
    }
    if (state.runtimeConfig && url.startsWith('/api/')) {
      return `${state.runtimeConfig.apiBaseUrl.replace(/\/$/, '')}${url.slice('/api'.length)}`;
    }
    return url;
  }

  async function fetchJson(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (state.token) {
      headers.Authorization = `Bearer ${state.token}`;
    }
    if (!headers['Content-Type'] && options.body) {
      headers['Content-Type'] = 'application/json';
    }
    const response = await fetch(resolveRequestUrl(url), { ...options, headers });
    if (!response.ok) {
      const text = await response.text();
      if (response.status === 401 && state.token) {
        // Local dev often restarts with a new JWT secret while the browser still
        // has a token signed by the old secret. Clear only this portal's session
        // so the user lands back on the login form instead of a dead init error.
        clearIdentity();
        renderLoginState(false);
        throw new Error('登录已过期，请重新登录。');
      }
      throw new Error(text || '请求失败');
    }
    return response.json();
  }

  function showMessage(message) {
    window.alert(message);
  }

  function statusLabel(status, type = '') {
    const source = type === 'work_order' ? WORK_ORDER_STATUS_LABELS : REQUEST_STATUS_LABELS;
    return source[status] || WORK_ORDER_STATUS_LABELS[status] || REQUEST_STATUS_LABELS[status] || status || '未填写';
  }

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function formatSectionValue(value) {
    if (value === null || value === undefined || value === '') {
      return '未填写';
    }
    if (typeof value === 'object') {
      try {
        return JSON.stringify(value);
      } catch (error) {
        return '未填写';
      }
    }
    return value;
  }

  function formatDateTime(value) {
    if (!value) {
      return '未填写';
    }
    const raw = String(value).trim().replace(' ', 'T');
    const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? raw : `${raw}+08:00`;
    const date = new Date(normalized);
    return Number.isNaN(date.getTime()) ? String(value) : BUSINESS_DATETIME_FORMATTER.format(date);
  }

  function beijingTodayString() {
    return BUSINESS_DATE_FORMATTER.format(new Date());
  }

  function parseBusinessDate(value) {
    const date = new Date(`${value}T00:00:00`);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function formatBusinessDate(date) {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
  }

  function addBusinessDays(date, days) {
    const next = new Date(date.getTime());
    next.setDate(next.getDate() + days);
    return next;
  }

  function weekStartForBusinessDate(value) {
    const date = parseBusinessDate(value);
    if (!date) {
      return beijingTodayString();
    }
    const day = date.getDay();
    const offset = day === 0 ? -6 : 1 - day;
    return formatBusinessDate(addBusinessDays(date, offset));
  }

  function getScheduleWeekStart() {
    if (!state.scheduleWeekStart) {
      state.scheduleWeekStart = weekStartForBusinessDate(beijingTodayString());
    }
    return state.scheduleWeekStart;
  }

  function scheduleWeekRange() {
    const start = parseBusinessDate(getScheduleWeekStart());
    const safeStart = start || parseBusinessDate(weekStartForBusinessDate(beijingTodayString()));
    return {
      dateFrom: formatBusinessDate(safeStart),
      dateTo: formatBusinessDate(addBusinessDays(safeStart, 6)),
    };
  }

  function renderKeyValueItem(label, value) {
    return `
      <div class="detail-item">
        <strong>${escapeHtml(label)}</strong>
        <div>${escapeHtml(value || '未填写')}</div>
      </div>
    `;
  }

  function formatTaskContent(value) {
    const raw = String(value || '').trim();
    if (!raw) {
      return '<div class="meta">任务：未填写</div>';
    }
    const labels = ['任务', '故障确认', '维修方案', '最快响应策略', '最低成本策略', '责任大工策略', '现场动作', '成本核算', '物料清单', '执行要求', '备件/仓库', '候选来源', '人工确认事项', '说明'];
    let normalized = raw.replace(/\s+/g, ' ');
    labels.forEach((label) => {
      normalized = normalized.replace(new RegExp(`\\s*${label}[：:]`, 'g'), `\n${label}:`);
    });
    const lines = normalized
      .split(/\n+/)
      .map((line) => line.trim())
      .filter(Boolean);
    return `
      <div class="task-lines">
        ${lines.map((line) => {
          const match = line.match(/^([^：:]{1,16})[：:](.*)$/);
          if (!match) {
            return `<div class="task-line">${escapeHtml(line)}</div>`;
          }
          return `
            <div class="task-line">
              <span class="task-label">${escapeHtml(match[1])}</span>
              <span class="task-value">${escapeHtml(match[2].trim() || '未填写')}</span>
            </div>
          `;
        }).join('')}
      </div>
    `;
  }

  function firstBusinessSnapshot(plans) {
    const plan = (plans || []).find((item) => item.content?.business_snapshot);
    return plan?.content?.business_snapshot || {};
  }

  function mergeVehicleSnapshot(vehicleSnapshot, businessSnapshot) {
    const businessVehicle = businessSnapshot.vehicle || {};
    const businessCustomer = businessSnapshot.customer || {};
    return {
      vehicle: {
        ...businessVehicle,
        ...(vehicleSnapshot.vehicle || {}),
      },
      customer: {
        ...businessCustomer,
        ...(vehicleSnapshot.customer || {}),
      },
    };
  }

  function formatMoney(value) {
    if (value === null || value === undefined || value === '') {
      return '未计算';
    }
    const number = Number(value);
    if (!Number.isFinite(number)) {
      return String(value);
    }
    return `${number.toFixed(2)} 元`;
  }

  function renderPlanCost(plan) {
    const proposal = plan.content?.delta_proposal || {};
    const snapshot = plan.content?.business_snapshot || {};
    const materials = Array.isArray(snapshot.materials) ? snapshot.materials : [];
    const serviceWarehouse = materials.find((item) => item && item.warehouse)?.warehouse
      || snapshot.warehouse
      || snapshot.customer?.warehouse
      || '未匹配';
    const dispatchStation = proposal.station || '未匹配';
    const pricePending = proposal.material_price_status === 'price_pending' || materials.some((item) => item.price_status === 'price_pending');
    const missing = pricePending
      ? '物料价格待补，暂不计算成本/报价/毛利'
      : (proposal.distance_warning || (!proposal.total_cost && proposal.total_cost !== 0 ? '成本待计算' : ''));
    const costValue = pricePending || proposal.total_cost === undefined || proposal.total_cost === null || proposal.total_cost === ''
      ? '价格待补'
      : formatMoney(proposal.total_cost);
    const revenueValue = pricePending || proposal.total_revenue === undefined || proposal.total_revenue === null || proposal.total_revenue === ''
      ? '价格待补'
      : formatMoney(proposal.total_revenue);
    const profitValue = pricePending || proposal.total_profit === undefined || proposal.total_profit === null || proposal.total_profit === ''
      ? '价格待补'
      : formatMoney(proposal.total_profit);
    const onsiteFeeValue = pricePending || proposal.onsite_service_fee === undefined || proposal.onsite_service_fee === null || proposal.onsite_service_fee === ''
      ? '价格待补'
      : formatMoney(proposal.onsite_service_fee);
    const distanceSurchargeValue = pricePending || proposal.distance_surcharge === undefined || proposal.distance_surcharge === null || proposal.distance_surcharge === ''
      ? '价格待补'
      : formatMoney(proposal.distance_surcharge);
    const travelFeeValue = pricePending || proposal.travel_fee === undefined || proposal.travel_fee === null || proposal.travel_fee === ''
      ? '价格待补'
      : formatMoney(proposal.travel_fee);
    const distanceValue = proposal.distance === undefined || proposal.distance === null || proposal.distance === ''
      ? '待计算'
      : `${String(proposal.distance)} km`;
    return `
      <div class="plan-cost-grid">
        ${renderKeyValueItem('预计物料+工时成本', costValue)}
        ${renderKeyValueItem('预计报价', revenueValue)}
        ${renderKeyValueItem('预计毛利', profitValue)}
        ${renderKeyValueItem('矿点参考距离', distanceValue)}
        ${renderKeyValueItem('上门服务费', onsiteFeeValue)}
        ${renderKeyValueItem('超距费', distanceSurchargeValue)}
        ${renderKeyValueItem('距离收费合计', travelFeeValue)}
        ${renderKeyValueItem('服务仓', serviceWarehouse)}
        ${renderKeyValueItem('出工站点', dispatchStation)}
        ${renderKeyValueItem('距离来源', proposal.distance_note || '客户矿点档案，100km 内按上门服务费，超出部分按每 km 加收')}
        ${missing ? renderKeyValueItem('计算说明', missing) : ''}
      </div>
    `;
  }

  function formatMetric(value, suffix = '') {
    if (value === null || value === undefined || value === '') {
      return '待计算';
    }
    return `${escapeHtml(String(value))}${suffix}`;
  }

  function renderPlanListBlock(items) {
    const rows = Array.isArray(items)
      ? items.map((item) => String(item || '').trim()).filter(Boolean)
      : (String(items || '').trim() ? [String(items).trim()] : []);
    if (!rows.length) {
      return '<div class="helper">待补充</div>';
    }
    return `<ul>${rows.map((item) => `<li>${escapeHtml(item)}</li>`).join('')}</ul>`;
  }

  function renderPlanParagraphBlock(text, fallbackItems) {
    const value = String(text || '').trim();
    if (value) {
      return `<p>${escapeHtml(value)}</p>`;
    }
    const rows = Array.isArray(fallbackItems)
      ? fallbackItems.map((item) => String(item || '').trim()).filter(Boolean)
      : [];
    if (!rows.length) {
      return '<div class="helper">待补充</div>';
    }
    return `<p>${escapeHtml(rows.join('；'))}</p>`;
  }

  function renderRequiredMaterialsBlock(materials) {
    const rows = Array.isArray(materials) ? materials : [];
    if (!rows.length) {
      return '<div class="helper">未形成自动物料清单</div>';
    }
    return `
      <div class="structured-material-list">
        ${rows.map((item) => `
          <div class="structured-material-row">
            <strong>${escapeHtml(item.name || item.spare_code || '未命名物料')}</strong>
            <span>编码：${escapeHtml(item.spare_code || item.new_code || '未填写')}</span>
            <span>数量：${escapeHtml(String(item.quantity || 1))}</span>
            <span>仓库：${escapeHtml(item.warehouse || '待确认仓库')}</span>
            <span>价格：${item.price_status === 'price_pending' ? '价格待补' : formatMoney(item.quote_price)}</span>
          </div>
        `).join('')}
      </div>
    `;
  }

  function renderStructuredPlanContent(plan) {
    const content = plan.content || {};
    const engineering = content.proposal_engineering || {};
    const strategyText = content.cost_strategy_text || engineering.cost_strategy_text || engineering.task_content?.cost_strategy_text || '';
    const strategyPoints = content.cost_strategy_points
      || engineering.cost_strategy_points
      || engineering.task_content?.cost_strategy_points
      || content.repair_action_points
      || engineering.repair_action_points
      || engineering.task_content?.repair_steps;
    const rawMaterials = content.required_materials || engineering.required_materials || [];
    const materials = Array.isArray(rawMaterials) ? rawMaterials : [];
    const engineerCost = content.engineer_cost_breakdown || engineering.engineer_cost_breakdown || {};
    const materialCost = content.material_cost_breakdown || engineering.material_cost_breakdown || {};
    const quote = content.quote_breakdown || engineering.quote_breakdown || {};
    const hasStructured = strategyPoints || materials.length || Object.keys(engineerCost).length || Object.keys(materialCost).length || Object.keys(quote).length;
    if (!hasStructured) {
      return formatTaskContent(content.task_content);
    }
    const scheduledDate = content.scheduled_date || engineering.dispatch_facts?.scheduled_date || '';
    const scheduleWindow = content.schedule_window || engineering.dispatch_facts?.schedule_window || '';
    const scheduleText = [scheduledDate, scheduleWindow].filter(Boolean).join(' ') || content.scheduled_at || '待确认时段';
    const engineerName = content.assigned_engineer_name || content.engineer_name || engineering.dispatch_facts?.staff || '待分配';
    const station = engineering.dispatch_facts?.station || content.delta_proposal?.station || '待确认';
    const serviceWarehouse = engineering.dispatch_facts?.service_warehouse
      || (content.business_snapshot?.materials || []).find((item) => item && item.warehouse)?.warehouse
      || content.business_snapshot?.customer?.warehouse
      || '待确认仓库';
    return `
      <div class="structured-plan">
        <div class="structured-plan-block">
          <strong>分配大工与时段</strong>
          <p>大工：${escapeHtml(engineerName)}；时段：${escapeHtml(scheduleText)}；出工站点：${escapeHtml(station)}。</p>
        </div>
        <div class="structured-plan-block">
          <strong>维修方案</strong>
          ${renderPlanParagraphBlock(strategyText, strategyPoints)}
        </div>
        <div class="structured-plan-block">
          <strong>所需物料</strong>
          ${renderRequiredMaterialsBlock(materials)}
          <p class="helper">服务仓：${escapeHtml(serviceWarehouse)}</p>
        </div>
        <div class="structured-plan-block">
          <strong>距离/时间成本</strong>
          <p>大工到矿距离成本：${escapeHtml(engineerCost.distance_status || '待补充大工到矿距离表')}；大工时间成本：${escapeHtml(engineerCost.time_cost_status || '待补充大工时间成本表')}；暂不进入最终报价。</p>
          <p>物料/服务仓到矿参考距离：${formatMetric(materialCost.reference_distance_km, ' km')}；上门服务费：${formatMoney(materialCost.onsite_service_fee)}；超距费：${formatMoney(materialCost.distance_surcharge)}；距离收费合计：${formatMoney(materialCost.travel_fee)}；物料到矿时间成本：${escapeHtml(materialCost.time_cost_status || '待补充物料到矿时间成本表')}。</p>
        </div>
        <div class="structured-plan-block">
          <strong>最终报价</strong>
          <p>物料/安装报价：${formatMoney(quote.material_install_quote)}；上门服务费：${formatMoney(quote.onsite_service_fee)}；超距费：${formatMoney(quote.distance_surcharge)}；最终报价：${formatMoney(quote.total_quote)}；预计毛利：${formatMoney(quote.total_profit)}。</p>
        </div>
      </div>
    `;
  }

  function materialReviewStatusClass(statusText, codeMapText) {
    const status = String(statusText || '');
    const codeMap = String(codeMapText || '');
    if (status.includes('已匹配') && codeMap.includes('已找到')) {
      return 'ok';
    }
    if (status.includes('多候选') || status.includes('缺失')) {
      return 'warn';
    }
    return 'attention';
  }

  function materialReviewCandidates(item) {
    if (Array.isArray(item['候选列表']) && item['候选列表'].length) {
      return item['候选列表'];
    }
    return String(item['候选项'] || '')
      .split('；')
      .filter(Boolean)
      .map((candidate) => ({ name: candidate, code: '', score: '', code_map: '' }));
  }

  function renderMaterialMatchReviewItem(item) {
    const statusClass = materialReviewStatusClass(item['匹配状态'], item['一料多码']);
    const candidates = materialReviewCandidates(item).map((candidate) => `
      <div class="material-candidate-row">
        <span>${escapeHtml(candidate.name || '未命名物料')}</span>
        <code>${escapeHtml(candidate.code || '无编码')}</code>
        <span>${escapeHtml(candidate.score || '无分数')}</span>
        <span class="material-code-map ${String(candidate.code_map || '').includes('已找到') ? 'ok' : 'warn'}">${escapeHtml(candidate.code_map || '待确认')}</span>
      </div>
    `).join('');
    return `
      <div class="material-review-item">
        <div class="material-review-header">
          <span class="material-status ${statusClass}">${escapeHtml(item['匹配状态'] || '待确认')}</span>
          <span class="material-code-map ${String(item['一料多码'] || '').includes('已找到') ? 'ok' : 'warn'}">一料多码：${escapeHtml(item['一料多码'] || '待确认')}</span>
        </div>
        <div class="material-review-grid">
          <div class="material-review-block">
            <span>历史信息</span>
            <strong>${escapeHtml(item['历史物料'] || '未记录')}</strong>
            <code>${escapeHtml(item['历史编码'] || '未记录')}</code>
          </div>
          <div class="material-review-block">
            <span>当前车型表命中</span>
            <strong>${escapeHtml(item['当前车型表命中'] || '未命中')}</strong>
            <code>${escapeHtml(item['当前物料编码'] || '未命中')}</code>
          </div>
        </div>
        <div class="material-review-reason">${escapeHtml(item['原因'] || '待确认')}</div>
        <details class="material-candidates" open>
          <summary>候选项</summary>
          <div class="material-candidate-header">
            <span>物料名</span><span>编码</span><span>分数</span><span>一料多码</span>
          </div>
          ${candidates || '<div class="helper">无候选项</div>'}
        </details>
      </div>
    `;
  }

  function asArray(value) {
    return Array.isArray(value) ? value : [];
  }

  function getProcessingPayload(processingResult) {
    const result = processingResult?.result || {};
    const analysis = processingResult?.analysis || result.analysis || {};
    return {
      result,
      analysis,
      order: processingResult?.order || result.order || {},
      humanFallback: processingResult?.human_fallback || result.human_fallback || {},
      waitingSpare: processingResult?.waiting_spare || result.waiting_spare || {},
    };
  }

  function renderEvidenceCase(caseItem, label) {
    const spares = caseItem.spares && typeof caseItem.spares === 'object'
      ? Object.entries(caseItem.spares).map(([name, item]) => {
        const detail = item && typeof item === 'object' ? item : {};
        const code = detail.code || detail.spare_code || '';
        const quantity = detail.quantity || '';
        return `${name}${code ? `(${code})` : ''}${quantity ? ` x${quantity}` : ''}`;
      })
      : [];
    const transferability = caseItem.transferability && typeof caseItem.transferability === 'object'
      ? Object.entries(caseItem.transferability)
        .filter(([, value]) => value !== undefined && value !== null && value !== '')
        .map(([key, value]) => `${key}: ${formatSectionValue(value)}`)
        .join('；')
      : '';
    return `
      <div class="evidence-item">
        <div class="evidence-item-head">
          <strong>${escapeHtml(label)}：${escapeHtml(caseItem.request_id || '未记录')}</strong>
          <span class="tag">${escapeHtml(caseItem.evidence_type || caseItem.relation_type || '证据')}</span>
        </div>
        <div class="meta">相似度：${escapeHtml(formatSectionValue(caseItem.similarity ?? '未记录'))} | 车辆：${escapeHtml(caseItem.car_id || '未记录')} | 矿点：${escapeHtml(caseItem.mine_name || '未记录')}</div>
        <div class="meta">故障描述：${escapeHtml(caseItem.description || '未记录')}</div>
        <div class="meta">历史方案：${escapeHtml(caseItem.repair_plan || '未记录')}</div>
        <div class="meta">历史物料：${escapeHtml(spares.length ? spares.join('；') : '无历史物料或未解析')}</div>
        ${transferability ? `<div class="meta">可迁移性：${escapeHtml(transferability)}</div>` : ''}
      </div>
    `;
  }

  function renderEvidenceCasesSection(evidence) {
    const groups = [
      ['supporting_cases', '支持案例'],
      ['weak_cases', '弱相关案例'],
      ['conflicting_cases', '冲突/不可用案例'],
    ];
    const html = groups.map(([key, label]) => {
      const cases = asArray(evidence?.[key]);
      if (!cases.length) return '';
      return `
        <details class="evidence-group" ${key === 'supporting_cases' ? 'open' : ''}>
          <summary>${label}（${cases.length}）</summary>
          ${cases.map((item) => renderEvidenceCase(item, label)).join('')}
        </details>
      `;
    }).join('');
    return html ? `<div class="evidence-block"><h4>历史案例证据</h4>${html}</div>` : '';
  }

  function renderMaterialEvidenceRow(item, index) {
    const candidates = asArray(item.candidates).slice(0, 8).map((candidate) => `
      <div class="meta">候选：${escapeHtml(candidate.parts_name || candidate.name || '未命名')} | 编码：${escapeHtml(candidate.parts_code || candidate.code || '无')} | 分数：${escapeHtml(formatSectionValue(candidate.score ?? ''))} | 一料多码：${candidate.material_code_found ? '有' : '缺失'}</div>
    `).join('');
    const selected = item.selected_candidate || {};
    const llmReview = item.llm_candidate_review || {};
    const isRelevanceRow = !item.selected_candidate && !item.candidates && (item.decision || item.confidence !== undefined);
    if (isRelevanceRow) {
      return `
        <div class="evidence-item">
          <div class="evidence-item-head">
            <strong>历史物料相关性 ${index + 1}：${escapeHtml(item.history_name || item.name || '未记录')}</strong>
            <span class="tag">${escapeHtml(item.decision || '待确认')}</span>
          </div>
          <div class="meta">历史编码：${escapeHtml(item.history_code || '未记录')} | 来源案例：${escapeHtml(item.source_case_id || item.request_id || '未记录')} | 置信度：${escapeHtml(formatSectionValue(item.confidence ?? ''))}</div>
          <div class="meta">原因：${escapeHtml(item.reason || '未记录')}</div>
        </div>
      `;
    }
    return `
      <div class="evidence-item">
        <div class="evidence-item-head">
          <strong>物料证据 ${index + 1}：${escapeHtml(item.history_name || item.name || '未记录')}</strong>
          <span class="tag">${escapeHtml(item.status || item.decision || '待确认')}</span>
        </div>
        <div class="meta">历史编码：${escapeHtml(item.history_code || '未记录')} | 来源案例：${escapeHtml(item.source_case_id || item.request_id || '未记录')}</div>
        <div class="meta">匹配结果：${escapeHtml(selected.parts_name || selected.name || '未命中')} | 编码：${escapeHtml(selected.parts_code || selected.code || '未命中')}</div>
        <div class="meta">原因：${escapeHtml(item.reason || llmReview.reason || '未记录')}</div>
        ${candidates || '<div class="helper">无候选物料明细</div>'}
      </div>
    `;
  }

  function collectMaterialEvidence(payload) {
    const sources = [
      payload.analysis?.spare_match_review,
      payload.analysis?.material_match_review,
      payload.analysis?.material_relevance_rows,
      payload.result?.analysis?.spare_match_review,
      payload.result?.analysis?.material_match_review,
      payload.result?.analysis?.material_relevance_rows,
      payload.humanFallback?.spare_match_review,
      payload.humanFallback?.material_relevance_rows,
      payload.humanFallback?.material_match_review,
      payload.waitingSpare?.spare_match_review,
      payload.waitingSpare?.material_relevance_rows,
      payload.waitingSpare?.material_match_review,
    ];
    return sources.flatMap((value) => asArray(value)).filter((item) => item && typeof item === 'object');
  }

  function renderMaterialEvidenceSection(payload) {
    const materialEvidence = collectMaterialEvidence(payload);
    const planMaterials = asArray(payload.businessSnapshot?.materials || payload.content?.business_snapshot?.materials);
    const requiredSpares = payload.analysis?.spare_required && typeof payload.analysis.spare_required === 'object'
      ? Object.entries(payload.analysis.spare_required)
      : [];
    const orderSpares = payload.order?.spare_required && typeof payload.order.spare_required === 'object'
      ? Object.entries(payload.order.spare_required)
      : [];
    const materialRows = materialEvidence.map(renderMaterialEvidenceRow).join('');
    const selectedRows = planMaterials.map((item) => `
      <div class="meta">最终候选物料：${escapeHtml(item.name || item.code || '未命名')} | 编码：${escapeHtml(item.code || '无编码')} | 数量：${escapeHtml(formatSectionValue(item.quantity || 1))} | 价格：${escapeHtml(item.price_status === 'price_pending' ? '待补' : formatMoney(item.total_price || 0))} | 一料多码：${item.code_map_missing ? '待复核' : '已确认/不需要'}</div>
    `).join('');
    const requiredRows = requiredSpares.map(([key, item]) => {
      const detail = item && typeof item === 'object' ? item : {};
      const pricing = detail.pricing_info || {};
      const priceText = detail.price_missing || pricing.price_missing ? '待补' : formatMoney(pricing.total_price || 0);
      return `<div class="meta">选中候选物料：${escapeHtml(detail.name || key)} | 编码：${escapeHtml(detail.new_code || key)} | 数量：${escapeHtml(formatSectionValue(detail.quantity || 1))} | 价格：${escapeHtml(priceText)} | 一料多码：${detail.code_map_missing ? '待复核' : '已确认/不需要'}</div>`;
    }).join('');
    const orderRows = orderSpares.map(([key, item]) => {
      const detail = item && typeof item === 'object' ? item : {};
      return `<div class="meta">最终备件：${escapeHtml(detail.name || key)} | 编码：${escapeHtml(detail.new_code || detail.spare_code || detail.code || key)} | 数量：${escapeHtml(formatSectionValue(detail.quantity || 1))} | 仓库：${escapeHtml(detail.warehouse || '待确认')}</div>`;
    }).join('');
    if (!materialRows && !orderRows && !selectedRows && !requiredRows) {
      return '<div class="evidence-block"><h4>物料匹配证据</h4><div class="helper">本次没有自动确认的物料，也没有返回可展示的物料候选证据。</div></div>';
    }
    return `<div class="evidence-block"><h4>物料匹配证据</h4>${selectedRows}${requiredRows}${orderRows}${materialRows}</div>`;
  }

  function renderProposalEvidenceSection(payload) {
    const proposals = payload.analysis?.proposals || {};
    const rows = Object.entries(proposals)
      .filter(([, proposal]) => proposal && typeof proposal === 'object')
      .map(([key, proposal]) => `
        <div class="meta">候选来源：${escapeHtml(key)} | 大工：${escapeHtml(proposal.staff || '未分配')} | 日期：${escapeHtml(proposal.scheduled_date || '未记录')} | 距离：${escapeHtml(formatSectionValue(proposal.distance ?? '未记录'))} | 成本：${escapeHtml(formatSectionValue(proposal.total_cost ?? '未记录'))} | 响应天数：${escapeHtml(formatSectionValue(proposal.response_days ?? '未记录'))}</div>
      `).join('');
    return rows ? `<div class="evidence-block"><h4>派工候选证据</h4>${rows}</div>` : '';
  }

  function renderProcessingEvidence(processingResult) {
    if (!processingResult) return '';
    const payload = getProcessingPayload(processingResult);
    const evidence = payload.analysis?.llm_trace?.steps?.evidence_interpretation
      || payload.analysis?.history_evidence
      || payload.result?.analysis?.history_evidence
      || {};
    const content = [
      renderEvidenceCasesSection(evidence),
      renderMaterialEvidenceSection(payload),
      renderProposalEvidenceSection(payload),
    ].filter(Boolean).join('');
    if (!content) return '';
    return `
      <div class="processing-evidence hidden" data-processing-evidence>
        <div class="event-card">
          <strong>匹配证据明细</strong>
          <div class="meta">用于复核系统为什么推荐当前故障、物料和派工方案。</div>
          ${content}
        </div>
      </div>
    `;
  }

  function renderProcessingViewSection(processingView, processingResult) {
    if (!processingView) {
      return '<div class="helper">暂无处理器结果</div>';
    }
    const evidenceHtml = renderProcessingEvidence(processingResult);
    const evidenceButton = evidenceHtml
      ? '<button type="button" class="secondary" data-processing-action="toggle_evidence">显示匹配证据</button>'
      : '';
    const evidenceSectionTypes = new Set([
      'material_match_review',
      'material_relevance',
      'history_evidence_summary',
      'similar_cases',
      'open_stage_trace',
      'quality_warnings',
    ]);
    const sections = (processingView.sections || [])
      .filter((section) => !evidenceSectionTypes.has(section.type))
      .map((section) => {
      const itemsHtml = section.type === 'material_match_review'
        ? (section.items || []).map(renderMaterialMatchReviewItem).join('')
        : (section.items || []).map((item) => {
          if ('label' in item || 'value' in item) {
            return `<div class="meta">${escapeHtml(item.label || '')}：${escapeHtml(formatSectionValue(item.value))}</div>`;
          }
          return `<div class="meta">${Object.entries(item).map(([key, value]) => `${escapeHtml(key)}：${escapeHtml(formatSectionValue(value))}`).join(' | ')}</div>`;
        }).join('');
      return `
        <div class="event-card">
          <strong>${escapeHtml(section.title || section.type || '处理信息')}</strong>
          ${itemsHtml || '<div class="helper">暂无明细</div>'}
        </div>
      `;
    }).join('');
    const seenActions = new Set();
    const actions = (processingView.actions || []).filter((action) => {
      const code = String(action.code || '');
      const label = String(action.label || '');
      if (code === 'toggle_evidence' || code === 'show_match_evidence' || label.includes('匹配证据')) {
        return false;
      }
      if (seenActions.has(code)) {
        return false;
      }
      seenActions.add(code);
      return true;
    }).map((action) => `
      <button type="button" class="secondary" data-processing-action="${escapeHtml(action.code)}">${escapeHtml(action.label || action.code)}</button>
    `).join('') + evidenceButton;
    const rawJson = processingResult && processingView.raw_available
      ? `<details><summary>原始处理结果</summary><pre>${escapeHtml(JSON.stringify(processingResult.result || processingResult, null, 2))}</pre></details>`
      : '';
    return `
      <div class="event-card">
        <strong>${escapeHtml(processingView.title || '处理器结果')} <span class="tag">${escapeHtml(processingView.processor_status || '')}</span></strong>
        <div class="meta">${escapeHtml(processingView.summary || '')}</div>
        <div class="meta">下一步：${escapeHtml(processingView.operator_next_action || '待确认')}</div>
        ${processingResult ? `<div class="meta">快照：${escapeHtml(processingResult.data_snapshot_id || '未记录')} | Trace：${escapeHtml(processingResult.trace_id || '未记录')}</div>` : ''}
        <div class="inline-actions">${actions}</div>
      </div>
      ${sections}
      ${evidenceHtml}
      ${rawJson}
    `;
  }

  function bindProcessingActions(container, requestId) {
    container.querySelectorAll('[data-processing-action]').forEach((button) => {
      button.addEventListener('click', async () => {
        const action = button.dataset.processingAction;
        if (action === 'toggle_evidence') {
          const evidence = container.querySelector('[data-processing-evidence]');
          if (!evidence) {
            return;
          }
          const isHidden = evidence.classList.toggle('hidden');
          button.textContent = isHidden ? '显示匹配证据' : '隐藏匹配证据';
          return;
        }
        if (action === 'manual_reprocess') {
          await fetchJson(`/api/ops/requests/${requestId}/reprocess`, {
            method: 'POST',
            body: JSON.stringify({ reason: 'operator_manual_reprocess' }),
          });
          showMessage('已创建重新处理任务，请运行 worker 或等待后台处理');
          await refreshAll();
          return;
        }
        if (action === 'submit_review' || action === 'custom_review') {
          showMessage('请在候选方案区域提交人工审核');
          return;
        }
        if (action === 'mark_manual_review') {
          showMessage('当前版本会在错误详情中保留人工处理原因，请在请求备注或自定义方案中处理');
          return;
        }
      });
    });
  }

  function closeRequestDetailModal() {
    state.selectedRequestId = null;
    els.requestDetailModal.classList.add('hidden');
    els.requestDetailModal.setAttribute('aria-hidden', 'true');
  }

  function openRequestDetailModal() {
    els.requestDetailModal.classList.remove('hidden');
    els.requestDetailModal.setAttribute('aria-hidden', 'false');
  }

  function persistIdentity(payload) {
    state.token = payload.access_token;
    state.user = {
      user_id: payload.user_id,
      name: payload.name,
      role: payload.role,
    };
    localStorage.setItem(TOKEN_KEY, state.token);
    localStorage.setItem(USER_KEY, JSON.stringify(state.user));
    renderCurrentUser();
  }

  function clearIdentity() {
    state.token = '';
    state.user = null;
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
    renderCurrentUser();
  }

  function renderCurrentUser() {
    if (!state.user) {
      els.currentUser.textContent = '未登录';
      return;
    }
    els.currentUser.textContent = `${state.user.name} | ${state.user.user_id} | ${ROLE_LABELS[state.user.role] || state.user.role}`;
  }

  function renderLoginState(isLoggedIn) {
    els.loginPanel.classList.toggle('hidden', isLoggedIn);
    els.opsShell.classList.toggle('hidden', !isLoggedIn);
    els.refreshAll.classList.toggle('hidden', !isLoggedIn);
    els.logoutBtn.classList.toggle('hidden', !isLoggedIn);
    els.notificationModeControl?.classList.toggle('hidden', !(isLoggedIn && PORTAL_ROLE === 'admin'));
    document.querySelectorAll('[data-tab="engineer-schedule"], #tab-engineer-schedule').forEach((element) => {
      element.classList.toggle('hidden', !(isLoggedIn && PORTAL_ROLE === 'admin'));
    });
  }

  function renderStatusOptions(selectElement, items, includeAll) {
    const options = [];
    if (includeAll) {
      options.push('<option value="">全部状态</option>');
    }
    items.forEach((item) => {
      const selected = selectElement.dataset.defaultValue === item ? 'selected' : '';
      options.push(`<option value="${item}" ${selected}>${statusLabel(item)}</option>`);
    });
    selectElement.innerHTML = options.join('');
  }

  function getInternalUsersByRole(role) {
    return (state.internalUsers || []).filter((item) => {
      const roles = item.roles || [];
      return roles.includes(role);
    });
  }

  function buildEngineerOptions(selectedUserId = '') {
    const engineerUsers = getInternalUsersByRole('engineer');
    const hasSelectedUser = selectedUserId && engineerUsers.some((item) => item.userid === selectedUserId);
    const options = ['<option value="">请选择工程师</option>'];
    engineerUsers.forEach((item) => {
      const selected = item.userid === selectedUserId ? 'selected' : '';
      options.push(`<option value="${item.userid}" ${selected}>${item.name} (${item.userid})</option>`);
    });
    if (selectedUserId && !hasSelectedUser) {
      options.push(`<option value="${selectedUserId}" selected>当前工单工程师 (${selectedUserId})</option>`);
    }
    return options.join('');
  }

  function buildWindowOptions(selectedWindow = '') {
    const normalized = normalizeScheduleWindow(selectedWindow);
    const options = ['<option value="">请选择时间窗</option>'];
    ['上午', '下午', '晚上'].forEach((value) => {
      const selected = value === normalized ? 'selected' : '';
      options.push(`<option value="${value}" ${selected}>${value}</option>`);
    });
    return options.join('');
  }

  function normalizeScheduleWindow(value = '') {
    const trimmed = String(value || '').trim();
    if (['上午', '下午', '晚上'].includes(trimmed)) {
      return trimmed;
    }
    const hourMatch = trimmed.match(/^(\d{1,2}):/);
    if (!hourMatch) {
      return '';
    }
    const hour = Number(hourMatch[1]);
    if (Number.isNaN(hour)) {
      return '';
    }
    if (hour < 12) return '上午';
    if (hour < 18) return '下午';
    return '晚上';
  }

  function parseScheduledSlot(rawValue = '') {
    const trimmed = String(rawValue || '').trim();
    const broadMatch = trimmed.match(/^(\d{4}-\d{2}-\d{2})\s+(上午|下午|晚上)$/);
    if (broadMatch) {
      return { date: broadMatch[1], window: broadMatch[2] };
    }
    const match = trimmed.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2})/);
    if (!match) {
      return { date: '', window: '' };
    }
    const hour = Number(match[2]);
    if (Number.isNaN(hour) || hour < 0 || hour > 23) {
      return { date: match[1], window: '' };
    }
    return {
      date: match[1],
      window: normalizeScheduleWindow(`${hour}:00`),
    };
  }

  function buildScheduledAt(dateValue, windowValue) {
    if (!dateValue || !windowValue) {
      return '';
    }
    return `${dateValue} ${windowValue}`;
  }

  function buildCustomPlanTitle(plan, planCode) {
    const normalizedTitle = String(plan?.title || '').trim();
    if (normalizedTitle) {
      return `${normalizedTitle}-人工调整版`;
    }
    return `方案${planCode}-人工调整版`;
  }

  function applyEngineerSelection(formElement) {
    const selectElement = formElement.querySelector('select[name="engineer_selector"]');
    const nameInput = formElement.querySelector('input[name="engineer_name"]');
    const userIdInput = formElement.querySelector('input[name="engineer_wecom_userid"]');
    if (!selectElement || !nameInput || !userIdInput) {
      return;
    }
    const selectedUser = getInternalUsersByRole('engineer').find((item) => item.userid === selectElement.value);
    if (!selectedUser) {
      if (!selectElement.value) {
        nameInput.value = '';
        userIdInput.value = '';
      }
      return;
    }
    nameInput.value = selectedUser.name;
    userIdInput.value = selectedUser.userid;
  }

  function setActiveTab(tabName) {
    document.querySelectorAll('.tab').forEach((tab) => {
      tab.classList.toggle('active', tab.dataset.tab === tabName);
    });
    document.querySelectorAll('.tab-panel').forEach((panel) => {
      panel.classList.toggle('active', panel.id === `tab-${tabName}`);
      panel.style.display = panel.id === `tab-${tabName}` ? 'block' : 'none';
    });
  }

  function maybeRedirectForExpectedRole() {
    const params = new URLSearchParams(window.location.search);
    const expected = params.get('expected_role');
    if (!expected || expected === PORTAL_ROLE || !state.runtimeConfig) {
      return;
    }
    const map = {
      engineer: state.runtimeConfig.engineerBaseUrl,
      dispatcher: state.runtimeConfig.opsBaseUrl,
      admin: state.runtimeConfig.adminBaseUrl,
    };
    const base = map[expected];
    if (!base) {
      return;
    }
    window.location.replace(`${base.replace(/\/$/, '')}${window.location.search}${window.location.hash}`);
  }

  async function init() {
    bindEvents();
    // Apply the default tab immediately so the first paint only shows the
    // active business panel instead of briefly rendering every tab section.
    setActiveTab('reviews');
    renderCurrentUser();
    await loadRuntimeConfig();
    maybeRedirectForExpectedRole();
    if (!state.token) {
      renderLoginState(false);
      return;
    }
    if (!state.user || state.user.role !== PORTAL_ROLE) {
      clearIdentity();
      renderLoginState(false);
      showMessage('当前门户与登录身份不一致，请重新登录。');
      return;
    }
    try {
      await loadInternalUsers();
    } catch (error) {
      clearIdentity();
      renderLoginState(false);
      showMessage('登录已失效，请重新登录。');
      return;
    }
    renderLoginState(true);
    await refreshAll();
  }

  async function loadRuntimeConfig() {
    state.runtimeConfig = await fetchRuntimeConfig();
    els.runtimeHint.textContent = PORTAL_ROLE === 'admin'
      ? '管理后台已连接，可查看请求、派发工单并处理管理员操作'
      : '调度工作台已连接，可审核请求并派发工单';
    els.reviewStatusFilter.dataset.defaultValue = 'PENDING_REVIEW';
    renderStatusOptions(els.reviewStatusFilter, state.runtimeConfig.requestStatuses, false);
    renderStatusOptions(els.requestStatusFilter, state.runtimeConfig.requestStatuses, true);
    renderStatusOptions(els.workOrderStatusFilter, state.runtimeConfig.workOrderStatuses, true);
  }

  async function loadInternalUsers() {
    if (PORTAL_ROLE !== 'admin') {
      state.internalUsers = [];
      return;
    }
    state.internalUsers = await fetchJson('/api/auth/internal-users');
  }

  async function loadNotificationMode() {
    if (PORTAL_ROLE !== 'admin' || !els.notificationModeControl) {
      return;
    }
    state.notificationMode = await fetchJson('/api/ops/notification-mode');
    renderNotificationMode();
  }

  function renderNotificationMode() {
    if (PORTAL_ROLE !== 'admin' || !els.notificationModeControl) {
      return;
    }
    const mode = state.notificationMode?.mode || 'internal_test';
    const receivers = state.notificationMode?.internal_test_receivers || [];
    els.notificationModeControl.classList.toggle('hidden', false);
    els.notificationModeControl.classList.toggle('mode-control-test', mode === 'internal_test');
    els.notificationModeControl.classList.toggle('mode-control-public', mode === 'public');
    els.notificationModeLabel.textContent = mode === 'internal_test'
      ? `通知模式：内测（发送给 ${receivers.join('、')}）`
      : '通知模式：公测（发送给管理员和对应大工）';
    if (els.toggleNotificationMode) {
      els.toggleNotificationMode.textContent = mode === 'internal_test' ? '切到公测' : '切到内测';
    }
  }

  async function toggleNotificationMode() {
    if (PORTAL_ROLE !== 'admin') {
      return;
    }
    const current = state.notificationMode?.mode || 'internal_test';
    const next = current === 'internal_test' ? 'public' : 'internal_test';
    const label = next === 'internal_test'
      ? '内测模式：所有企业微信通知都会发给 13554763921、13828712060。'
      : '公测模式：企业微信通知会发给对应管理员和大工。';
    if (!window.confirm(`确认切换到${label}`)) {
      return;
    }
    state.notificationMode = await fetchJson('/api/ops/notification-mode', {
      method: 'POST',
      body: JSON.stringify({ mode: next }),
    });
    renderNotificationMode();
  }

  function bindEvents() {
    document.querySelectorAll('.tab').forEach((button) => {
      button.addEventListener('click', () => setActiveTab(button.dataset.tab));
    });
    els.loginForm.addEventListener('submit', onLoginSubmit);
    els.logoutBtn.addEventListener('click', onLogout);
    els.refreshAll.addEventListener('click', () => refreshAll().catch((error) => showMessage(error.message)));
    els.toggleNotificationMode?.addEventListener('click', () => toggleNotificationMode().catch((error) => showMessage(error.message)));
    document.getElementById('load-reviews').addEventListener('click', () => loadReviews().catch((error) => showMessage(error.message)));
    document.getElementById('load-requests').addEventListener('click', () => loadRequests().catch((error) => showMessage(error.message)));
    document.getElementById('load-work-orders').addEventListener('click', () => loadWorkOrders().catch((error) => showMessage(error.message)));
    els.loadEngineerSchedule?.addEventListener('click', () => loadEngineerSchedule().catch((error) => showMessage(error.message)));
    els.closeRequestDetail?.addEventListener('click', closeRequestDetailModal);
    els.requestDetailModal?.addEventListener('click', (event) => {
      if (event.target === els.requestDetailModal) {
        closeRequestDetailModal();
      }
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !els.requestDetailModal.classList.contains('hidden')) {
        closeRequestDetailModal();
      }
    });
  }

  async function onLoginSubmit(event) {
    event.preventDefault();
    const formData = new FormData(event.currentTarget);
    try {
      const data = await fetchJson('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({
          user_id: formData.get('user_id'),
          password: formData.get('password'),
          target_role: PORTAL_ROLE,
        }),
      });
      if (data.need_role_selection) {
        showMessage(`该账号包含多个身份（${data.available_roles.join('、')}），请从对应门户入口登录。`);
        return;
      }
      if (data.role === 'engineer') {
        persistIdentity(data);
        const base = (state.runtimeConfig?.engineerBaseUrl || '').replace(/\/$/, '');
        window.location.href = `${base}/`;
        return;
      }
      if (data.role !== PORTAL_ROLE) {
        throw new Error('当前账号不能访问此门户');
      }
      persistIdentity(data);
      await loadInternalUsers();
      renderLoginState(true);
      await refreshAll();
    } catch (error) {
      showMessage(`登录失败：${error.message}`);
    }
  }

  function onLogout() {
    closeRequestDetailModal();
    clearIdentity();
    renderLoginState(false);
  }

  async function refreshAll() {
    await Promise.all([loadNotificationMode(), loadSummary(), loadReviews(), loadRequests(), loadWorkOrders(), loadEngineerSchedule()]);
  }

  async function loadSummary() {
    const data = await fetchJson('/api/ops/dashboard/summary');
    Object.entries(summaryIds).forEach(([key, element]) => {
      element.textContent = data[key] || 0;
    });
  }

  async function loadEngineerSchedule() {
    if (!els.engineerSchedule || PORTAL_ROLE !== 'admin') {
      return;
    }
    const range = scheduleWeekRange();
    const params = new URLSearchParams();
    params.set('date_from', range.dateFrom);
    params.set('date_to', range.dateTo);
    state.engineerSchedule = await fetchJson(`/api/ops/engineers/schedule?${params.toString()}`);
    renderEngineerScheduleByEngineer();
  }

  function renderEngineerSchedule() {
    const data = state.engineerSchedule;
    if (!els.engineerSchedule || !data) {
      return;
    }
    const engineers = data.engineers || [];
    const dates = data.dates || [];
    const windows = data.windows || [];
    const cells = data.cells || {};
    if (!engineers.length) {
      els.engineerSchedule.innerHTML = '<div class="empty-state">暂无大工名单</div>';
      return;
    }
    const headerCells = dates.map((day) => {
      const parts = formatScheduleDayParts(day);
      return `<th><span class="schedule-weekday">${escapeHtml(parts.weekday)}</span><small>${escapeHtml(parts.dateLabel)}</small></th>`;
    }).join('');
    const rows = windows.map((windowName) => {
      const dateCells = dates.map((day) => {
        const cards = engineers.flatMap((engineer) => {
          const cell = cells?.[engineer.userid]?.[day]?.[windowName] || { count: 0, work_orders: [] };
          return (cell.work_orders || []).map((item) => ({ ...item, engineer }));
        });
        const cardsHtml = cards.map((item) => {
          const pending = (item.pending_adjustments || []).length > 0;
          const priority = schedulePriority(item.status);
          const adjustable = isScheduleAdjustable(item.status);
          return `
          <button type="button" draggable="${adjustable ? 'true' : 'false'}" class="schedule-card ${scheduleStatusClass(item.status)} ${pending ? 'schedule-pending' : ''} ${adjustable ? '' : 'schedule-locked'}" data-work-order-id="${item.id}" data-work-order-status="${escapeHtml(item.status || '')}" data-engineer-userid="${escapeHtml(item.engineer.userid)}" data-engineer-name="${escapeHtml(item.engineer.name)}" aria-label="调整 ${escapeHtml(item.work_order_no)} 排班">
            <span class="schedule-card-title">${escapeHtml(item.work_order_no)}</span>
            <span class="schedule-card-text">${escapeHtml(item.customer_name || '未填写客户')}</span>
            <span class="schedule-card-text">${escapeHtml(item.location || '未填写地点')}</span>
            <span class="schedule-card-footer">
              <span class="priority-pill ${priority.className}"><i></i>${escapeHtml(priority.label)}</span>
              <span class="schedule-card-engineer">${escapeHtml(item.engineer.name)}</span>
            </span>
            ${pending ? '<span class="schedule-card-badge">待确认</span>' : ''}
          </button>
        `;
        }).join('');
        return `
          <td class="content-cell ${cards.length ? 'busy' : 'free'}" data-schedule-date="${escapeHtml(day)}" data-schedule-window="${escapeHtml(windowName)}">
            ${cardsHtml || '<div class="empty-placeholder">空</div>'}
          </td>
        `;
      }).join('');
      return `
        <tr>
          <th class="period-cell">${escapeHtml(windowName)}</th>
          ${dateCells}
        </tr>
      `;
    }).join('');
    els.engineerSchedule.innerHTML = `
      <div class="schedule-container">
        <div class="schedule-header">
          <div class="title-section">
            <h2><span class="schedule-title-icon" aria-hidden="true"></span>总排班表</h2>
            <p>上午 / 下午 / 晚上拖拽调整时间安排 · ${escapeHtml(data.date_from)} 至 ${escapeHtml(data.date_to)} · ${engineers.length} 位大工</p>
          </div>
          <div class="schedule-legend">
            <span><i class="legend-dot priority-high"></i>高优先级</span>
            <span><i class="legend-dot priority-medium"></i>中优先级</span>
            <span><i class="legend-dot priority-low"></i>低优先级</span>
          </div>
        </div>
        <div class="schedule-week-controls" aria-label="排班周切换">
          <button type="button" class="secondary-btn" data-schedule-week="prev">上一周</button>
          <button type="button" class="secondary-btn" data-schedule-week="current">本周</button>
          <button type="button" class="secondary-btn" data-schedule-week="next">下一周</button>
          <label>
            选择日期
            <input type="date" data-schedule-week-date value="${escapeHtml(data.date_from)}" />
          </label>
        </div>
        <div class="schedule-scroll">
        <table class="schedule-table timetable">
          <thead>
            <tr><th><span>时段 /</span><span>星期</span></th>${headerCells}</tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
        </div>
        ${renderPendingScheduleAdjustments(data.pending_adjustments || [])}
      </div>
    `;
    bindScheduleWeekControls();
    els.engineerSchedule.querySelectorAll('[data-work-order-id]').forEach((button) => {
      button.addEventListener('click', async () => {
        setActiveTab('work-orders');
        await selectWorkOrder(Number(button.dataset.workOrderId));
      });
      button.addEventListener('dragstart', (event) => {
        if (!isScheduleAdjustable(button.dataset.workOrderStatus)) {
          event.preventDefault();
          showMessage('\u5df2\u5b8c\u6210\u6216\u5df2\u53d6\u6d88\u7684\u5de5\u5355\u4e0d\u80fd\u8c03\u6574\u6392\u73ed');
          return;
        }
        state.scheduleDrag = {
          workOrderId: Number(button.dataset.workOrderId),
          engineerUserId: button.dataset.engineerUserid || '',
          engineerName: button.dataset.engineerName || '',
        };
        event.dataTransfer.effectAllowed = 'move';
      });
      button.addEventListener('dragend', () => {
        state.scheduleDrag = null;
      });
    });
    els.engineerSchedule.querySelectorAll('[data-schedule-date]').forEach((cell) => {
      cell.addEventListener('dragover', (event) => {
        if (!state.scheduleDrag) return;
        event.preventDefault();
        cell.classList.add('drag-over');
      });
      cell.addEventListener('dragleave', () => cell.classList.remove('drag-over'));
      cell.addEventListener('drop', async (event) => {
        event.preventDefault();
        cell.classList.remove('drag-over');
        if (!state.scheduleDrag) return;
        await submitAdminScheduleDrop(cell.dataset.scheduleDate, cell.dataset.scheduleWindow);
      });
    });
    bindScheduleRequestActions();
  }

  function renderJuniorEngineerList(juniorEngineers) {
    const rows = Array.isArray(juniorEngineers) ? juniorEngineers : [];
    const query = String(state.juniorEngineerQuery || '').trim().toLowerCase();
    const filteredRows = query
      ? rows.filter((engineer) => {
        const haystack = `${engineer.name || ''} ${engineer.userid || ''}`.toLowerCase();
        return haystack.includes(query);
      })
      : rows;
    const listHtml = filteredRows.length
      ? filteredRows.map((engineer) => `
        <div class="junior-engineer-row">
          <div>
            <strong>${escapeHtml(engineer.name || engineer.userid || '未命名中工')}</strong>
            <small>${escapeHtml(engineer.userid || '未绑定 userid')}</small>
          </div>
          <span>${escapeHtml(engineer.status || 'active')}</span>
          <span>${escapeHtml(engineer.source || 'unknown')}</span>
        </div>
      `).join('')
      : '<div class="empty-state">暂无中工名单</div>';
    return `
      <div class="junior-engineer-panel">
        <div class="junior-engineer-header">
          <div>
            <h3>中工名单</h3>
            <p>仅展示名单，不参与排班、拖拽、派工或报价。</p>
          </div>
          <label>
            中工搜索
            <input type="search" data-junior-engineer-search placeholder="输入中工姓名或账号" value="${escapeHtml(state.juniorEngineerQuery || '')}" />
          </label>
        </div>
        <div class="junior-engineer-list">${listHtml}</div>
      </div>
    `;
  }

  function renderEngineerScheduleByEngineer() {
    const data = state.engineerSchedule;
    if (!els.engineerSchedule || !data) {
      return;
    }
    const engineers = data.engineers || [];
    const juniorEngineers = data.junior_engineers || [];
    const dates = data.dates || [];
    const windows = data.windows || [];
    const cells = data.cells || {};
    if (!engineers.length && !juniorEngineers.length) {
      els.engineerSchedule.innerHTML = '<div class="empty-state">暂无大工/中工名单</div>';
      return;
    }
    const query = String(state.scheduleEngineerQuery || '').trim().toLowerCase();
    const filteredEngineers = query
      ? engineers.filter((engineer) => {
        const haystack = `${engineer.name || ''} ${engineer.userid || ''}`.toLowerCase();
        return haystack.includes(query);
      })
      : engineers;
    const pageSize = Math.max(1, Number(state.schedulePageSize) || 8);
    const totalPages = Math.max(1, Math.ceil(filteredEngineers.length / pageSize));
    state.schedulePage = Math.min(Math.max(1, Number(state.schedulePage) || 1), totalPages);
    const pageStart = (state.schedulePage - 1) * pageSize;
    const visibleEngineers = filteredEngineers.slice(pageStart, pageStart + pageSize);

    const headerCells = dates.map((day) => {
      const parts = formatScheduleDayParts(day);
      return `<th><span class="schedule-weekday">${escapeHtml(parts.weekday)}</span><small>${escapeHtml(parts.dateLabel)}</small></th>`;
    }).join('');

    const renderCard = (item, engineer) => {
      const pending = (item.pending_adjustments || []).length > 0;
      const priority = schedulePriority(item.status);
      const adjustable = isScheduleAdjustable(item.status);
      return `
        <button type="button" draggable="${adjustable ? 'true' : 'false'}" class="schedule-card ${scheduleStatusClass(item.status)} ${pending ? 'schedule-pending' : ''} ${adjustable ? '' : 'schedule-locked'}" data-work-order-id="${item.id}" data-work-order-status="${escapeHtml(item.status || '')}" data-engineer-userid="${escapeHtml(engineer.userid)}" data-engineer-name="${escapeHtml(engineer.name)}" aria-label="调整 ${escapeHtml(item.work_order_no)} 排班">
          <span class="schedule-card-title">${escapeHtml(item.work_order_no)}</span>
          <span class="schedule-card-text">${escapeHtml(item.customer_name || '未填写客户')}</span>
          <span class="schedule-card-text">${escapeHtml(item.location || '未填写地点')}</span>
          <span class="schedule-card-footer">
            <span class="priority-pill ${priority.className}"><i></i>${escapeHtml(priority.label)}</span>
            <span class="schedule-card-engineer">${escapeHtml(engineer.name || engineer.userid)}</span>
          </span>
          ${pending ? '<span class="schedule-card-badge">待确认</span>' : ''}
        </button>
      `;
    };

    const rows = visibleEngineers.map((engineer) => {
      const dateCells = dates.map((day) => {
        const lanes = windows.map((windowName) => {
          const cell = cells?.[engineer.userid]?.[day]?.[windowName] || { count: 0, work_orders: [] };
          const cards = cell.work_orders || [];
          const cardsHtml = cards.map((item) => renderCard(item, engineer)).join('');
          return `
            <div class="schedule-window-lane ${cards.length ? 'busy' : 'free'}" data-schedule-date="${escapeHtml(day)}" data-schedule-window="${escapeHtml(windowName)}" data-target-engineer-userid="${escapeHtml(engineer.userid || '')}" data-target-engineer-name="${escapeHtml(engineer.name || '')}">
              <div class="schedule-window-label">${escapeHtml(windowName)}</div>
              <div class="schedule-window-content">${cardsHtml || '<div class="empty-placeholder">空</div>'}</div>
            </div>
          `;
        }).join('');
        return `<td class="content-cell engineer-day-cell">${lanes}</td>`;
      }).join('');
      return `
        <tr>
          <th class="period-cell engineer-cell">
            <span class="engineer-name-main">${escapeHtml(engineer.name || engineer.userid)}</span>
            <small>${escapeHtml(engineer.userid || '')}</small>
          </th>
          ${dateCells}
        </tr>
      `;
    }).join('') || `
      <tr>
        <td class="empty-state schedule-empty-row" colspan="${dates.length + 1}">未找到匹配的大工</td>
      </tr>
    `;

    els.engineerSchedule.innerHTML = `
      <div class="schedule-container">
        <div class="schedule-header">
          <div class="title-section">
            <h2><span class="schedule-title-icon" aria-hidden="true"></span>按大工查看排班</h2>
            <p>每行对应一位大工，单元格内按上午 / 下午 / 晚上查看与拖拽调整 · ${escapeHtml(data.date_from)} 至 ${escapeHtml(data.date_to)} · ${engineers.length} 位大工</p>
          </div>
          <div class="schedule-legend">
            <span><i class="legend-dot priority-high"></i>高优先级</span>
            <span><i class="legend-dot priority-medium"></i>中优先级</span>
            <span><i class="legend-dot priority-low"></i>低优先级</span>
          </div>
        </div>
        <div class="schedule-week-controls" aria-label="排班周切换">
          <button type="button" class="secondary-btn" data-schedule-week="prev">上一周</button>
          <button type="button" class="secondary-btn" data-schedule-week="current">本周</button>
          <button type="button" class="secondary-btn" data-schedule-week="next">下一周</button>
          <label>
            选择日期
            <input type="date" data-schedule-week-date value="${escapeHtml(data.date_from)}" />
          </label>
        </div>
        <div class="schedule-filter-controls" aria-label="大工筛选和分页">
          <label>
            大工搜索
            <input type="search" data-schedule-engineer-search placeholder="输入大工姓名或账号" value="${escapeHtml(state.scheduleEngineerQuery || '')}" />
          </label>
          <label>
            每页
            <select data-schedule-page-size>
              ${[5, 8, 12, 20].map((size) => `<option value="${size}" ${size === pageSize ? 'selected' : ''}>${size} 人</option>`).join('')}
            </select>
          </label>
          <div class="schedule-pagination">
            <button type="button" class="secondary-btn" data-schedule-page="prev" ${state.schedulePage <= 1 ? 'disabled' : ''}>上一页</button>
            <span>${state.schedulePage} / ${totalPages} 页 · ${filteredEngineers.length} / ${engineers.length} 人</span>
            <button type="button" class="secondary-btn" data-schedule-page="next" ${state.schedulePage >= totalPages ? 'disabled' : ''}>下一页</button>
          </div>
        </div>
        <div class="schedule-scroll">
          <table class="schedule-table timetable engineer-schedule-table">
            <thead>
              <tr><th><span>大工 /</span><span>星期</span></th>${headerCells}</tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
        ${renderJuniorEngineerList(juniorEngineers)}
        ${renderPendingScheduleAdjustments(data.pending_adjustments || [])}
      </div>
    `;

    bindScheduleWeekControls();
    bindScheduleEngineerControls(totalPages);
    els.engineerSchedule.querySelectorAll('[data-work-order-id]').forEach((button) => {
      button.addEventListener('click', async () => {
        setActiveTab('work-orders');
        await selectWorkOrder(Number(button.dataset.workOrderId));
      });
      button.addEventListener('dragstart', (event) => {
        if (!isScheduleAdjustable(button.dataset.workOrderStatus)) {
          event.preventDefault();
          showMessage('已完成或已取消的工单不能调整排班');
          return;
        }
        state.scheduleDrag = {
          workOrderId: Number(button.dataset.workOrderId),
          engineerUserId: button.dataset.engineerUserid || '',
          engineerName: button.dataset.engineerName || '',
        };
        event.dataTransfer.effectAllowed = 'move';
      });
      button.addEventListener('dragend', () => {
        state.scheduleDrag = null;
      });
    });
    els.engineerSchedule.querySelectorAll('[data-schedule-date]').forEach((cell) => {
      cell.addEventListener('dragover', (event) => {
        if (!state.scheduleDrag) return;
        event.preventDefault();
        cell.classList.add('drag-over');
      });
      cell.addEventListener('dragleave', () => cell.classList.remove('drag-over'));
      cell.addEventListener('drop', async (event) => {
        event.preventDefault();
        cell.classList.remove('drag-over');
        if (!state.scheduleDrag) return;
        await submitAdminScheduleDropForEngineer(
          cell.dataset.scheduleDate,
          cell.dataset.scheduleWindow,
          {
            userid: cell.dataset.targetEngineerUserid || '',
            name: cell.dataset.targetEngineerName || '',
          },
        );
      });
    });
    bindScheduleRequestActions();
  }

  async function submitAdminScheduleDropForEngineer(scheduledDate, scheduleWindow, targetEngineer) {
    const drag = state.scheduleDrag;
    if (!drag || !scheduledDate || !scheduleWindow) {
      return;
    }
    const target = targetEngineer || {};
    const adjustment = await openAdminScheduleConfirm(
      {
        ...drag,
        engineerUserId: target.userid || drag.engineerUserId,
        engineerName: target.name || drag.engineerName,
      },
      scheduledDate,
      scheduleWindow,
    );
    if (!adjustment) {
      return;
    }
    const reason = '管理台按大工排班表拖动调整';
    await fetchJson('/api/ops/schedule/adjustments', {
      method: 'POST',
      body: JSON.stringify({
        work_order_id: drag.workOrderId,
        target_engineer_userid: adjustment.targetEngineerUserId,
        target_engineer_name: adjustment.targetEngineerName,
        scheduled_date: scheduledDate,
        schedule_window: scheduleWindow,
        reason: adjustment.reason || reason,
      }),
    });
    showMessage('排班已调整');
    await Promise.all([loadEngineerSchedule(), loadWorkOrders()]);
  }

  function isScheduleAdjustable(status) {
    return !['DONE', 'CANCELLED'].includes(String(status || '').toUpperCase());
  }

  function bindScheduleWeekControls() {
    els.engineerSchedule.querySelectorAll('[data-schedule-week]').forEach((button) => {
      button.addEventListener('click', () => {
        const current = parseBusinessDate(getScheduleWeekStart()) || parseBusinessDate(weekStartForBusinessDate(beijingTodayString()));
        if (button.dataset.scheduleWeek === 'prev') {
          state.scheduleWeekStart = formatBusinessDate(addBusinessDays(current, -7));
        } else if (button.dataset.scheduleWeek === 'next') {
          state.scheduleWeekStart = formatBusinessDate(addBusinessDays(current, 7));
        } else {
          state.scheduleWeekStart = weekStartForBusinessDate(beijingTodayString());
        }
        loadEngineerSchedule().catch((error) => showMessage(error.message));
      });
    });
    els.engineerSchedule.querySelector('[data-schedule-week-date]')?.addEventListener('change', (event) => {
      const value = event.currentTarget.value;
      if (!value) {
        return;
      }
      state.scheduleWeekStart = weekStartForBusinessDate(value);
      loadEngineerSchedule().catch((error) => showMessage(error.message));
    });
  }

  function bindScheduleEngineerControls(totalPages) {
    const searchInput = els.engineerSchedule.querySelector('[data-schedule-engineer-search]');
    searchInput?.addEventListener('input', (event) => {
      state.scheduleEngineerQuery = event.currentTarget.value || '';
      state.schedulePage = 1;
      renderEngineerScheduleByEngineer();
      const nextInput = els.engineerSchedule.querySelector('[data-schedule-engineer-search]');
      nextInput?.focus();
      nextInput?.setSelectionRange(nextInput.value.length, nextInput.value.length);
    });
    els.engineerSchedule.querySelector('[data-schedule-page-size]')?.addEventListener('change', (event) => {
      state.schedulePageSize = Number(event.currentTarget.value) || 8;
      state.schedulePage = 1;
      renderEngineerScheduleByEngineer();
    });
    els.engineerSchedule.querySelectorAll('[data-schedule-page]').forEach((button) => {
      button.addEventListener('click', () => {
        if (button.dataset.schedulePage === 'prev') {
          state.schedulePage = Math.max(1, state.schedulePage - 1);
        } else {
          state.schedulePage = Math.min(totalPages, state.schedulePage + 1);
        }
        renderEngineerScheduleByEngineer();
      });
    });
    const juniorSearchInput = els.engineerSchedule.querySelector('[data-junior-engineer-search]');
    juniorSearchInput?.addEventListener('input', (event) => {
      state.juniorEngineerQuery = event.currentTarget.value || '';
      renderEngineerScheduleByEngineer();
      const nextInput = els.engineerSchedule.querySelector('[data-junior-engineer-search]');
      nextInput?.focus();
      nextInput?.setSelectionRange(nextInput.value.length, nextInput.value.length);
    });
  }

  function renderPendingScheduleAdjustments(items) {
    if (!items.length) {
      return '<div class="schedule-requests empty-state">暂无待确认排班调整</div>';
    }
    return `
      <div class="schedule-requests">
        <h3>待确认排班调整</h3>
        ${items.map((item) => `
          <div class="schedule-request-card">
            <div>
              <strong>工单 #${escapeHtml(item.work_order_id)} · ${escapeHtml(item.requester_name || item.source)}</strong>
              <div class="meta">${escapeHtml(item.original_scheduled_date)} ${escapeHtml(item.original_schedule_window)} → ${escapeHtml(item.target_scheduled_date)} ${escapeHtml(item.target_schedule_window)}</div>
              <div class="meta">${escapeHtml(item.original_engineer_name)} → ${escapeHtml(item.target_engineer_name)}</div>
              <div class="meta">原因：${escapeHtml(item.reason || '未填写')}</div>
            </div>
            <div class="inline-actions">
              <button type="button" data-schedule-approve="${item.id}">同意</button>
              <button type="button" class="secondary-btn" data-schedule-reject="${item.id}">驳回</button>
            </div>
          </div>
        `).join('')}
      </div>
    `;
  }

  function bindScheduleRequestActions() {
    els.engineerSchedule.querySelectorAll('[data-schedule-approve]').forEach((button) => {
      button.addEventListener('click', async () => {
        const comment = window.prompt('审批意见', '同意调整');
        if (comment === null) return;
        await fetchJson(`/api/ops/schedule/adjustment-requests/${button.dataset.scheduleApprove}/approve`, {
          method: 'POST',
          body: JSON.stringify({ comment }),
        });
        showMessage('已同意排班调整');
        await Promise.all([loadEngineerSchedule(), loadWorkOrders()]);
      });
    });
    els.engineerSchedule.querySelectorAll('[data-schedule-reject]').forEach((button) => {
      button.addEventListener('click', async () => {
        const comment = window.prompt('驳回原因', '不同意调整');
        if (comment === null) return;
        await fetchJson(`/api/ops/schedule/adjustment-requests/${button.dataset.scheduleReject}/reject`, {
          method: 'POST',
          body: JSON.stringify({ comment }),
        });
        showMessage('已驳回排班调整');
        await loadEngineerSchedule();
      });
    });
  }

  async function submitAdminScheduleDrop(scheduledDate, scheduleWindow) {
    const drag = state.scheduleDrag;
    if (!drag || !scheduledDate || !scheduleWindow) {
      return;
    }
    const adjustment = await openAdminScheduleConfirm(drag, scheduledDate, scheduleWindow);
    if (!adjustment) {
      return;
    }
    await fetchJson('/api/ops/schedule/adjustments', {
      method: 'POST',
      body: JSON.stringify({
        work_order_id: drag.workOrderId,
        target_engineer_userid: adjustment.targetEngineerUserId,
        target_engineer_name: adjustment.targetEngineerName,
        scheduled_date: scheduledDate,
        schedule_window: scheduleWindow,
        reason: adjustment.reason,
      }),
    });
    showMessage('排班已调整');
    await Promise.all([loadEngineerSchedule(), loadWorkOrders()]);
  }

  function openAdminScheduleConfirm(drag, scheduledDate, scheduleWindow) {
    return new Promise((resolve) => {
      const users = (state.engineerSchedule?.engineers || []).filter((item) => item.userid);
      const options = users.map((item) => `
        <option value="${escapeHtml(item.userid)}" ${item.userid === drag.engineerUserId ? 'selected' : ''}>
          ${escapeHtml(item.name || item.userid)}（${escapeHtml(item.userid)}）
        </option>
      `).join('');
      const overlay = document.createElement('div');
      overlay.className = 'schedule-adjust-overlay';
      overlay.innerHTML = `
        <div class="schedule-adjust-dialog" role="dialog" aria-modal="true" aria-labelledby="schedule-adjust-title">
          <div class="schedule-adjust-header">
            <h3 id="schedule-adjust-title">确认调整排班</h3>
            <button type="button" class="secondary-btn" data-schedule-cancel>关闭</button>
          </div>
          <form class="schedule-adjust-form">
            <div class="schedule-adjust-summary">
              <strong>工单 #${escapeHtml(drag.workOrderId)}</strong>
              <span>调整到 ${escapeHtml(formatScheduleDay(scheduledDate))} ${escapeHtml(scheduleWindow)}</span>
            </div>
            <label>
              目标大工
              <select name="engineer_userid">
                ${options || `<option value="${escapeHtml(drag.engineerUserId || '')}">${escapeHtml(drag.engineerName || drag.engineerUserId || '原大工')}</option>`}
              </select>
            </label>
            <label>
              调整原因
              <textarea name="reason" required>管理台拖动调整排班</textarea>
            </label>
            <div class="inline-actions schedule-adjust-actions">
              <button type="submit">确认同步数据库</button>
              <button type="button" class="secondary-btn" data-schedule-cancel>取消</button>
            </div>
          </form>
        </div>
      `;
      const close = (value) => {
        overlay.remove();
        resolve(value);
      };
      overlay.addEventListener('click', (event) => {
        if (event.target === overlay || event.target.closest('[data-schedule-cancel]')) {
          close(null);
        }
      });
      overlay.querySelector('form').addEventListener('submit', (event) => {
        event.preventDefault();
        const formData = new FormData(event.currentTarget);
        const targetEngineerUserId = String(formData.get('engineer_userid') || drag.engineerUserId || '').trim();
        const matchedEngineer = users.find((item) => item.userid === targetEngineerUserId);
        const reason = String(formData.get('reason') || '').trim();
        if (!reason) {
          showMessage('请输入排班调整原因');
          return;
        }
        close({
          targetEngineerUserId,
          targetEngineerName: matchedEngineer?.name || drag.engineerName || targetEngineerUserId,
          reason,
        });
      });
      document.body.appendChild(overlay);
      overlay.querySelector('textarea')?.focus();
    });
  }

  function formatScheduleDay(value) {
    const parts = formatScheduleDayParts(value);
    return `${parts.dateLabel} ${parts.weekday}`;
  }

  function formatScheduleDayParts(value) {
    const date = new Date(`${value}T00:00:00`);
    if (Number.isNaN(date.getTime())) {
      return { weekday: value, dateLabel: value };
    }
    const weekdays = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
    return { weekday: weekdays[date.getDay()], dateLabel: value.slice(5) };
  }

  function scheduleStatusClass(status) {
    if (status === 'DONE') return 'priority-low';
    if (status === 'IN_PROGRESS') return 'priority-medium';
    if (status === 'CANCELLED') return 'priority-muted';
    return 'priority-high';
  }

  function schedulePriority(status) {
    if (status === 'DONE') return { className: 'priority-low', label: '低' };
    if (status === 'IN_PROGRESS') return { className: 'priority-medium', label: '中' };
    if (status === 'CANCELLED') return { className: 'priority-muted', label: '停' };
    return { className: 'priority-high', label: '高' };
  }

  async function loadReviews() {
    const status = els.reviewStatusFilter.value || 'PENDING_REVIEW';
    state.reviews = await fetchJson(`/api/ops/reviews?status=${encodeURIComponent(status)}`);
    renderReviewList();
    if (state.reviews.length > 0) {
      const firstId = state.selectedReviewId && state.reviews.find((item) => item.id === state.selectedReviewId)
        ? state.selectedReviewId
        : state.reviews[0].id;
      await selectReview(firstId);
    } else {
      state.selectedReviewId = null;
      els.reviewDetail.innerHTML = '当前没有待审核请求';
    }
  }

  function renderReviewList() {
    els.reviewList.innerHTML = state.reviews.map((item) => `
      <button class="list-item ${item.id === state.selectedReviewId ? 'active' : ''}" data-review-id="${item.id}">
        <h3>${item.request_no}</h3>
        <div class="meta">${item.customer_name} | ${item.customer_phone}${item.vehicle_plate ? ` | 车牌：${item.vehicle_plate}` : ''}</div>
        <div class="meta">${item.location}</div>
        <div><span class="tag">${statusLabel(item.status)}</span><span class="helper">${item.problem_type}</span></div>
      </button>
    `).join('');
    els.reviewList.querySelectorAll('[data-review-id]').forEach((button) => {
      button.addEventListener('click', async () => {
        await selectReview(Number(button.dataset.reviewId));
      });
    });
  }

  async function selectReview(requestId) {
    state.selectedReviewId = requestId;
    renderReviewList();
    const detail = await fetchJson(`/api/ops/reviews/${requestId}`);
    let materialOptions = null;
    try {
      materialOptions = await fetchJson(`/api/ops/requests/${requestId}/material-options`);
    } catch (error) {
      materialOptions = { options: [], error: error.message };
    }
    renderReviewDetail(detail, materialOptions);
  }

  function normalizeMaterialItem(rawCode, item) {
    const payload = item && typeof item === 'object' ? item : {};
    return {
      code: String(payload.new_code || payload.spare_code || payload.code || rawCode || '').trim(),
      name: String(payload.new_name || payload.name || rawCode || '').trim(),
      quantity: Number(payload.quantity || 1) || 1,
      sheet: payload.sheet || '',
    };
  }

  function extractPlanMaterials(plan = {}) {
    const source = plan.materials
      || plan.spares
      || plan.delta_order?.spare_required
      || plan.delta_fallback?.spare_unknown
      || plan.delta_fallback?.spare_unknow
      || {};
    if (Array.isArray(source)) {
      return source.map((item) => normalizeMaterialItem(item.code, item)).filter((item) => item.code || item.name);
    }
    return Object.entries(source).map(([code, item]) => normalizeMaterialItem(code, item)).filter((item) => item.code || item.name);
  }

  function materialOptionLabel(option) {
    const name = option.name ? `${option.name} ` : '';
    const standard = option.quantity ? ` · 标配${option.quantity}` : '';
    return `${name}${option.code}${standard}`;
  }

  function renderMaterialSelect(options, selectedCode) {
    const normalizedSelected = String(selectedCode || '').trim();
    const hasSelected = normalizedSelected && options.some((option) => option.code === normalizedSelected);
    const optionRows = ['<option value="">请选择物料</option>'];
    if (hasSelected === false && normalizedSelected) {
      optionRows.push(`<option value="${escapeHtml(normalizedSelected)}" selected>${escapeHtml(normalizedSelected)}（当前方案）</option>`);
    }
    options.forEach((option) => {
      const selected = option.code === normalizedSelected ? 'selected' : '';
      optionRows.push(`<option value="${escapeHtml(option.code)}" ${selected}>${escapeHtml(materialOptionLabel(option))}</option>`);
    });
    return `<select name="material_code">${optionRows.join('')}</select>`;
  }

  function renderMaterialRows(container, materials, options) {
    container.innerHTML = (materials || []).map((material) => `
      <div class="material-row" data-material-name="${escapeHtml(material.name || '')}" data-material-sheet="${escapeHtml(material.sheet || '')}">
        ${renderMaterialSelect(options, material.code)}
        <input type="number" name="material_quantity" min="1" step="1" value="${escapeHtml(material.quantity || 1)}" />
        <button type="button" class="secondary-btn" data-remove-material>删除</button>
      </div>
    `).join('') || '<div class="helper">当前方案没有自动物料；可点击 + 手动添加。</div>';
  }

  function bindMaterialEditor(reviewForm, materialOptionsPayload) {
    const rowsContainer = reviewForm.querySelector('#material-rows');
    const addButton = reviewForm.querySelector('#add-material-row');
    const options = materialOptionsPayload?.options || [];
    if (!rowsContainer || !addButton) {
      return;
    }
    addButton.addEventListener('click', () => {
      const rows = rowsContainer.querySelectorAll('.material-row');
      if (rows.length === 0) {
        rowsContainer.innerHTML = '';
      }
      rowsContainer.insertAdjacentHTML(
        'beforeend',
        `<div class="material-row">
          ${renderMaterialSelect(options, '')}
          <input type="number" name="material_quantity" min="1" step="1" value="1" />
          <button type="button" class="secondary-btn" data-remove-material>删除</button>
        </div>`,
      );
    });
    rowsContainer.addEventListener('click', (event) => {
      const button = event.target.closest('[data-remove-material]');
      if (!button) {
        return;
      }
      button.closest('.material-row')?.remove();
      if (rowsContainer.querySelectorAll('.material-row').length === 0) {
        rowsContainer.innerHTML = '<div class="helper">当前方案没有自动物料；可点击 + 手动添加。</div>';
      }
    });
  }

  function collectMaterialRows(reviewForm, materialOptionsPayload) {
    const options = materialOptionsPayload?.options || [];
    const optionMap = Object.fromEntries(options.map((option) => [option.code, option]));
    return Array.from(reviewForm.querySelectorAll('.material-row')).map((row) => {
      const code = row.querySelector('select[name="material_code"]')?.value || '';
      const quantityInput = Number(row.querySelector('input[name="material_quantity"]')?.value || 1);
      // The work-order contract expects a positive integer. Browsers can still
      // submit empty or invalid number inputs, so clamp here before serializing
      // the custom final_plan payload.
      const quantity = Number.isFinite(quantityInput) ? Math.max(1, Math.floor(quantityInput)) : 1;
      const option = optionMap[code] || {};
      return {
        code,
        name: option.name || row.dataset.materialName || code,
        quantity,
        sheet: option.sheet || row.dataset.materialSheet || '',
      };
    }).filter((item) => item.code);
  }

  function appendMaterialSummary(taskContent, materials) {
    const base = String(taskContent || '').trim();
    if (!materials.length) {
      return base;
    }
    const materialLines = materials.map((item) => `- ${item.name || item.code}(${item.code}) x${item.quantity}`);
    return `${base}\n物料清单：\n${materialLines.join('\n')}`.trim();
  }

  function renderReviewDetail(detail, materialOptionsPayload = null) {
    const request = detail.request;
    const plans = detail.plans || [];
    const processingResult = detail.processing_result || null;
    const processingView = detail.processing_view || null;
    const materialOptions = materialOptionsPayload?.options || [];
    const planContentByCode = Object.fromEntries(plans.map((plan) => [plan.plan_code, plan.content || {}]));
    const planByCode = Object.fromEntries(plans.map((plan) => [plan.plan_code, plan]));
    const defaultPlanCode = plans.find((plan) => plan.plan_code === 'A')?.plan_code || plans[0]?.plan_code || '';
    const defaultPlanContent = planContentByCode[defaultPlanCode] || {};
    const defaultSchedule = parseScheduledSlot(defaultPlanContent.scheduled_at || '');
    const planCards = plans.map((plan) => `
      <label class="plan-card">
        <div class="plan-card-header">
          <div class="plan-selector">
            <input type="radio" name="selected-plan" value="${plan.plan_code}" ${plan.plan_code === defaultPlanCode ? 'checked' : ''} />
            <strong>${plan.title}</strong>
          </div>
          <span class="tag">方案${plan.plan_code}</span>
        </div>
        <p>${plan.summary}</p>
        ${renderStructuredPlanContent(plan)}
      </label>
    `).join('');

    els.reviewDetail.innerHTML = `
      <div class="detail">
        <h3>请求详情</h3>
        <p><span class="tag">${statusLabel(request.status)}</span>${request.request_no}</p>
        <p>客户：${request.customer_name}（${request.customer_phone}）</p>
        ${request.vehicle_plate ? `<p>车牌号：${request.vehicle_plate}</p>` : ''}
        <p>地点：${request.location}</p>
        <p>问题类型：${request.problem_type}</p>
        <p>问题描述：${request.problem_desc}</p>
        <h3>处理器结果</h3>
        <div id="review-processing-actions">${renderProcessingViewSection(processingView, processingResult)}</div>
        <h3>候选方案</h3>
        <form id="review-decision-form">
          ${planCards}
          <div class="toolbar">
            <label><input type="radio" name="decision-mode" value="CUSTOM" checked /> 编辑后提交</label>
            <label><input type="radio" name="decision-mode" value="DIRECT" /> 直接采用选中方案</label>
          </div>
          <div id="custom-plan-fields" class="custom-plan-form">
            <label>审核人<input type="text" name="reviewer_name" value="${state.user ? state.user.name : '调度员'}" /></label>
            <label>最终标题<input type="text" name="title" placeholder="仅自定义时使用" /></label>
            <label>工程师账号
              <select name="engineer_selector">
                ${buildEngineerOptions(defaultPlanContent.engineer_wecom_userid || '')}
              </select>
            </label>
            <label>工程师姓名<input type="text" name="engineer_name" value="${defaultPlanContent.engineer_name || ''}" readonly /></label>
            <label>工程师企业微信账号<input type="text" name="engineer_wecom_userid" value="${defaultPlanContent.engineer_wecom_userid || ''}" readonly /></label>
            <label>出工日期<input type="date" name="scheduled_date" value="${defaultSchedule.date}" /></label>
            <label>时间窗
              <select name="scheduled_window">
                ${buildWindowOptions(defaultSchedule.window)}
              </select>
            </label>
            <label style="grid-column: 1 / -1;">任务内容<textarea name="task_content" placeholder="仅自定义时使用"></textarea></label>
            <div class="material-editor" style="grid-column: 1 / -1;">
              <div class="material-editor-header">
                <strong>物料清单</strong>
                <button type="button" id="add-material-row" class="secondary-btn">+</button>
              </div>
              <div class="helper">
                ${materialOptionsPayload?.error ? `物料表加载失败：${escapeHtml(materialOptionsPayload.error)}` : `当前车型物料表：${escapeHtml(materialOptionsPayload?.parts_sheet_name || '未加载')}，共 ${materialOptions.length} 项`}
              </div>
              <div id="material-rows"></div>
            </div>
            <label style="grid-column: 1 / -1;">备注<textarea name="comment" placeholder="选填备注"></textarea></label>
          </div>
          <div class="inline-actions">
            <button type="submit">提交人工决策</button>
          </div>
        </form>
      </div>
    `;
    bindProcessingActions(document.getElementById('review-processing-actions'), request.id);

    const reviewForm = document.getElementById('review-decision-form');
    const customPlanFields = document.getElementById('custom-plan-fields');
    const syncDecisionMode = () => {
      const mode = reviewForm.querySelector('input[name="decision-mode"]:checked')?.value || 'DIRECT';
      customPlanFields.classList.toggle('hidden', mode !== 'CUSTOM');
    };
    const syncReviewFormFromPlan = (options = {}) => {
      const { force = false } = options;
      const selectedPlanCode = reviewForm.querySelector('input[name="selected-plan"]:checked')?.value || defaultPlanCode;
      const selectedPlanMeta = planByCode[selectedPlanCode] || {};
      const selectedPlan = planContentByCode[selectedPlanCode] || {};
      const scheduledSlot = parseScheduledSlot(selectedPlan.scheduled_at || '');
      const engineerSelector = reviewForm.querySelector('select[name="engineer_selector"]');
      if (engineerSelector && selectedPlan.engineer_wecom_userid) {
        engineerSelector.value = selectedPlan.engineer_wecom_userid;
      }
      applyEngineerSelection(reviewForm);
      // Keep custom-mode defaults aligned with the currently selected plan so
      // dispatchers do not accidentally submit title/date/task content from
      // a previously selected option.
      const titleInput = reviewForm.querySelector('input[name="title"]');
      const scheduledDateInput = reviewForm.querySelector('input[name="scheduled_date"]');
      const scheduledWindowSelect = reviewForm.querySelector('select[name="scheduled_window"]');
      const taskContentInput = reviewForm.querySelector('textarea[name="task_content"]');
      const materialRows = reviewForm.querySelector('#material-rows');
      if (titleInput && (force || !titleInput.value)) {
        titleInput.value = buildCustomPlanTitle(selectedPlanMeta, selectedPlanCode);
      }
      if (scheduledDateInput && (force || !scheduledDateInput.value)) {
        scheduledDateInput.value = scheduledSlot.date || '';
      }
      if (scheduledWindowSelect && (force || !scheduledWindowSelect.value)) {
        scheduledWindowSelect.value = scheduledSlot.window || '';
      }
      if (taskContentInput && (force || !taskContentInput.value)) {
        taskContentInput.value = selectedPlan.task_content || '';
      }
      if (materialRows && force) {
        renderMaterialRows(materialRows, extractPlanMaterials(selectedPlan), materialOptions);
      }
    };
    reviewForm.querySelectorAll('input[name="selected-plan"]').forEach((radio) => {
      radio.addEventListener('change', () => syncReviewFormFromPlan({ force: true }));
    });
    reviewForm.querySelectorAll('input[name="decision-mode"]').forEach((radio) => {
      radio.addEventListener('change', syncDecisionMode);
    });
    reviewForm.querySelector('select[name="engineer_selector"]')?.addEventListener('change', () => applyEngineerSelection(reviewForm));
    bindMaterialEditor(reviewForm, materialOptionsPayload);
    syncReviewFormFromPlan({ force: true });
    syncDecisionMode();

    reviewForm.addEventListener('submit', async (event) => {
      event.preventDefault();
      const formData = new FormData(event.currentTarget);
      const basePlanCode = formData.get('selected-plan');
      const mode = formData.get('decision-mode');
      const payload = {
        reviewer_name: formData.get('reviewer_name') || (state.user ? state.user.name : '调度员'),
        comment: formData.get('comment') || '',
      };
      if (mode === 'CUSTOM') {
        const scheduledAt = buildScheduledAt(
          formData.get('scheduled_date') || '',
          formData.get('scheduled_window') || '',
        );
        if (!scheduledAt) {
          showMessage('请选择出工日期和时间窗');
          return;
        }
        payload.decision_type = 'CUSTOM';
        payload.base_plan_code = basePlanCode;
        const materials = collectMaterialRows(reviewForm, materialOptionsPayload);
        const taskContent = appendMaterialSummary(formData.get('task_content') || '', materials);
        payload.final_plan = {
          title: formData.get('title') || buildCustomPlanTitle(planByCode[basePlanCode] || {}, basePlanCode),
          engineer_name: formData.get('engineer_name') || '',
          engineer_wecom_userid: formData.get('engineer_wecom_userid') || '',
          scheduled_at: scheduledAt,
          task_content: taskContent,
          materials,
          summary: '人工调整后的最终方案',
        };
      } else {
        payload.decision_type = `USE_${basePlanCode}`;
      }
      try {
        await fetchJson(`/api/ops/reviews/${request.id}/decision`, {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        showMessage('审核提交成功，系统已生成工单');
        await refreshAll();
        setActiveTab('work-orders');
      } catch (error) {
        showMessage(`审核提交失败：${error.message}`);
      }
    });
  }

  async function loadRequests() {
    const status = els.requestStatusFilter.value;
    const phone = els.requestPhoneFilter.value.trim();
    const params = new URLSearchParams();
    if (status) params.set('status', status);
    if (phone) params.set('phone', phone);
    state.requests = await fetchJson(`/api/ops/requests?${params.toString()}`);
    els.requestList.innerHTML = state.requests.map((item) => `
      <div class="table-row clickable-row" data-request-id="${item.id}" role="button" tabindex="0" aria-label="查看请求 ${escapeHtml(item.request_no)} 的详情">
        <div><strong>${item.request_no}</strong><div class="meta">${item.customer_name}${item.vehicle_plate ? ` | 车牌：${item.vehicle_plate}` : ''}</div></div>
        <div>${item.problem_type}</div>
        <div>${item.location}</div>
        <div><span class="tag">${statusLabel(item.status)}</span></div>
        <div>${escapeHtml(formatDateTime(item.created_at))}</div>
      </div>
    `).join('') || '<div class="empty-state">暂无请求数据</div>';
    // Request list stays scannable, while one click reveals the complete
    // request payload in a dismissible modal.
    els.requestList.querySelectorAll('[data-request-id]').forEach((row) => {
      const openDetail = async () => {
        await showRequestDetailModal(Number(row.dataset.requestId));
      };
      row.addEventListener('click', openDetail);
      row.addEventListener('keydown', async (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          await openDetail();
        }
      });
    });
  }

  function renderRequestDetailModal(detail) {
    const request = detail.request || {};
    const attachments = detail.attachments || [];
    const plans = detail.plans || [];
    const decisions = detail.decisions || [];
    const workOrders = detail.work_orders || [];
    const processingResult = detail.processing_result || null;
    const processingView = detail.processing_view || null;
    const vehicleSnapshot = mergeVehicleSnapshot(detail.vehicle_snapshot || {}, firstBusinessSnapshot(plans));
    const vehicleInfo = vehicleSnapshot.vehicle || {};
    const customerInfo = vehicleSnapshot.customer || {};
    const attachmentsSection = attachments.length
      ? `
        <div class="attachment-list">
          ${attachments.map((url, index) => `
            <a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">附件 ${index + 1}</a>
          `).join('')}
        </div>
      `
      : '<div class="helper">未上传附件</div>';
    const decisionsSection = decisions.length
      ? decisions.map((decision) => `
        <div class="event-card">
          <strong>${escapeHtml(decision.decision_type)}</strong>
          <div class="meta">审核人：${escapeHtml(decision.reviewer_name || '未填写')} | 时间：${escapeHtml(formatDateTime(decision.created_at))}</div>
          <div class="meta">备注：${escapeHtml(decision.comment || '无备注')}</div>
          ${decision.final_plan ? `<div class="meta">最终方案：${escapeHtml(decision.final_plan.title || decision.base_plan_code || '未填写')}</div>` : ''}
          ${decision.audit ? `
            <details>
              <summary>AI 原始方案 / 人工最终方案</summary>
              <div class="meta">AI：${escapeHtml(decision.audit.ai_original_plan?.title || decision.base_plan_code || '未填写')} | ${escapeHtml(decision.audit.ai_original_plan?.scheduled_at || '未填写')}</div>
              <div class="meta">人工：${escapeHtml(decision.audit.human_final_plan?.title || decision.base_plan_code || '未填写')} | ${escapeHtml(decision.audit.human_final_plan?.scheduled_at || '未填写')}</div>
              <pre>${escapeHtml(JSON.stringify(decision.audit.changed_fields || {}, null, 2))}</pre>
            </details>
          ` : ''}
        </div>
      `).join('')
      : '<div class="helper">暂无审核记录</div>';
    const plansSection = plans.length
      ? plans.map((plan) => `
        <div class="event-card">
          <strong>${escapeHtml(plan.title)} <span class="tag">方案${escapeHtml(plan.plan_code)}</span></strong>
          <div class="meta">${escapeHtml(plan.summary || '无摘要')}</div>
          ${renderStructuredPlanContent(plan)}
        </div>
      `).join('')
      : '<div class="helper">暂无候选方案</div>';
    const workOrdersSection = workOrders.length
      ? workOrders.map((workOrder) => `
        <div class="event-card">
          <strong>${escapeHtml(workOrder.work_order_no)}</strong>
          <div class="meta">状态：${escapeHtml(statusLabel(workOrder.status, 'work_order'))} | 工程师：${escapeHtml(workOrder.engineer_name || '未填写')}</div>
          <div class="meta">计划时间：${escapeHtml(workOrder.scheduled_at || '未填写')}</div>
          <div class="meta">任务：${escapeHtml(workOrder.task_content || '未填写')}</div>
        </div>
      `).join('')
      : '<div class="helper">尚未生成关联工单</div>';

    els.requestDetailModalBody.innerHTML = `
      <div class="detail-section">
        <div class="detail-grid">
          ${renderKeyValueItem('请求编号', request.request_no)}
          ${renderKeyValueItem('状态', request.status)}
          ${renderKeyValueItem('客户姓名', request.customer_name)}
          ${renderKeyValueItem('联系电话', request.customer_phone)}
          ${renderKeyValueItem('车牌号', request.vehicle_plate || vehicleInfo.vehicle_plate || '未匹配')}
          ${renderKeyValueItem('VIN/车架号', vehicleInfo.entity_id || vehicleInfo.vin || '未匹配')}
          ${renderKeyValueItem('车型', vehicleInfo.car_type || '未匹配')}
          ${renderKeyValueItem('矿点/客户', customerInfo.mine_name || customerInfo.customer_name || vehicleInfo.customer_name || request.customer_name || '未匹配')}
          ${renderKeyValueItem('档案位置', customerInfo.location || request.location || '未匹配')}
          ${renderKeyValueItem('服务仓', customerInfo.warehouse || '未匹配')}
          ${renderKeyValueItem('矿区责任大工', customerInfo.senior_maintenance || customerInfo.mine_engineer || '未匹配')}
          ${renderKeyValueItem('质保到期', vehicleInfo.date_warranty_expire || vehicleInfo.warranty_expire_date || '未匹配')}
          ${renderKeyValueItem('车辆是否停运', request.service_suspension ? '是' : '否')}
          ${renderKeyValueItem('问题类型', request.problem_type)}
          ${renderKeyValueItem('提交时间', formatDateTime(request.created_at))}
        </div>
      </div>
      <div class="detail-section">
        <h3>问题描述</h3>
        <div class="detail-item">${escapeHtml(request.problem_desc || '未填写')}</div>
      </div>
      <div class="detail-section">
        <h3>上传附件</h3>
        ${attachmentsSection}
      </div>
      <div class="detail-section">
        <h3>处理器结果</h3>
        <div id="request-processing-actions">${renderProcessingViewSection(processingView, processingResult)}</div>
      </div>
      <div class="detail-section">
        <h3>审核记录</h3>
        ${decisionsSection}
      </div>
      <div class="detail-section">
        <h3>候选方案</h3>
        ${plansSection}
      </div>
      <div class="detail-section">
        <h3>关联工单</h3>
        ${workOrdersSection}
      </div>
    `;
    bindProcessingActions(document.getElementById('request-processing-actions'), request.id);
  }

  async function showRequestDetailModal(requestId) {
    state.selectedRequestId = requestId;
    openRequestDetailModal();
    els.requestDetailModalBody.innerHTML = '<div class="empty-state">正在加载请求详情...</div>';
    try {
      const detail = await fetchJson(`/api/ops/requests/${requestId}`);
      if (state.selectedRequestId !== requestId) {
        return;
      }
      renderRequestDetailModal(detail);
    } catch (error) {
      els.requestDetailModalBody.innerHTML = `<div class="empty-state">加载失败：${escapeHtml(error.message)}</div>`;
    }
  }

  async function loadWorkOrders() {
    const status = els.workOrderStatusFilter.value;
    const engineerName = els.workOrderEngineerFilter.value.trim();
    const params = new URLSearchParams();
    if (status) params.set('status', status);
    if (engineerName) params.set('engineer_name', engineerName);
    state.workOrders = await fetchJson(`/api/ops/work-orders?${params.toString()}`);
    renderWorkOrderList();
    if (state.workOrders.length > 0) {
      const firstId = state.selectedWorkOrderId && state.workOrders.find((item) => item.id === state.selectedWorkOrderId)
        ? state.selectedWorkOrderId
        : state.workOrders[0].id;
      await selectWorkOrder(firstId);
    } else {
      state.selectedWorkOrderId = null;
      els.workOrderDetail.innerHTML = '当前没有工单';
    }
  }

  function renderWorkOrderList() {
    els.workOrderList.innerHTML = state.workOrders.map((item) => `
      <button class="list-item ${item.id === state.selectedWorkOrderId ? 'active' : ''}" data-work-order-id="${item.id}">
        <h3>${item.work_order_no}</h3>
        <div class="meta">工程师：${item.engineer_name}</div>
        <div class="meta">时间：${item.scheduled_at}</div>
        <div><span class="tag">${statusLabel(item.status, 'work_order')}</span><span class="helper">派发次数：${item.dispatch_count}</span></div>
      </button>
    `).join('');
    els.workOrderList.querySelectorAll('[data-work-order-id]').forEach((button) => {
      button.addEventListener('click', async () => {
        await selectWorkOrder(Number(button.dataset.workOrderId));
      });
    });
  }

  async function selectWorkOrder(workOrderId) {
    state.selectedWorkOrderId = workOrderId;
    renderWorkOrderList();
    const detail = await fetchJson(`/api/ops/work-orders/${workOrderId}`);
    renderWorkOrderDetail(detail);
  }

  function renderWorkOrderDetail(detail) {
    const workOrder = detail.work_order;
    const request = detail.request;
    const events = detail.events || [];
    const workOrderSchedule = parseScheduledSlot(workOrder.scheduled_at || '');
    const redispatchForm = state.user && state.user.role === 'admin' && PORTAL_ROLE === 'admin'
      ? `
        <h3>重新派发</h3>
        <form id="redispatch-form" class="custom-plan-form">
          <label>工程师账号
            <select name="engineer_selector">
              ${buildEngineerOptions(workOrder.engineer_wecom_userid)}
            </select>
          </label>
          <label>工程师姓名<input type="text" name="engineer_name" value="${workOrder.engineer_name}" readonly /></label>
          <label>工程师企业微信账号<input type="text" name="engineer_wecom_userid" value="${workOrder.engineer_wecom_userid}" readonly /></label>
          <label>出工日期<input type="date" name="scheduled_date" value="${workOrderSchedule.date}" /></label>
          <label>时间窗<select name="scheduled_window">${buildWindowOptions(workOrderSchedule.window)}</select></label>
          <label style="grid-column: 1 / -1;">任务内容<input type="text" name="task_content" value="${workOrder.task_content}" /></label>
          <label style="grid-column: 1 / -1;">修改说明<textarea name="remark" placeholder="请输入重派发原因"></textarea></label>
          <div class="inline-actions"><button type="submit">保存并重新派发</button></div>
        </form>
      `
      : '<p class="helper">当前账号可查看工单，但只有管理员可以重新派发。</p>';
    const cancelForm = state.user && state.user.role === 'admin' && PORTAL_ROLE === 'admin' && workOrder.status !== 'CANCELLED' && workOrder.status !== 'DONE'
      ? `
        <h3>取消工单</h3>
        <form id="cancel-form" class="custom-plan-form">
          <label style="grid-column: 1 / -1;">取消说明<textarea name="remark" placeholder="请输入取消原因"></textarea></label>
          <div class="inline-actions"><button type="submit">取消工单</button></div>
        </form>
      `
      : '';

    els.workOrderDetail.innerHTML = `
      <div class="detail">
        <h3>工单详情</h3>
        <p><span class="tag">${statusLabel(workOrder.status, 'work_order')}</span>${workOrder.work_order_no}</p>
        <p>工程师：${workOrder.engineer_name}</p>
        <p>工程师账号：${workOrder.engineer_wecom_userid || '未填写'}</p>
        <p>时间：${workOrder.scheduled_at}</p>
        <p>任务：${workOrder.task_content}</p>
        <p>派发次数：${workOrder.dispatch_count}</p>
        ${request ? `<h3>来源请求</h3><p>${request.request_no} | ${request.customer_name} | ${request.location}</p>` : ''}
        ${redispatchForm}
        ${cancelForm}
        <h3>工单事件</h3>
        ${(events.length ? events.map((event) => `
          <div class="event-card">
            <strong>${event.event_type}</strong>
            <div class="meta">${escapeHtml(event.operator_name)} | ${escapeHtml(formatDateTime(event.created_at))}</div>
            <div class="meta">${event.remark || '无备注'}</div>
          </div>
        `).join('') : '<div class="empty-state">暂无事件记录</div>')}
      </div>
    `;

    const redispatchFormElement = document.getElementById('redispatch-form');
    if (redispatchFormElement) {
      redispatchFormElement.querySelector('select[name="engineer_selector"]')?.addEventListener('change', () => applyEngineerSelection(redispatchFormElement));
      applyEngineerSelection(redispatchFormElement);
      redispatchFormElement.addEventListener('submit', async (event) => {
        event.preventDefault();
        const formData = new FormData(event.currentTarget);
        const scheduledAt = buildScheduledAt(
          formData.get('scheduled_date') || '',
          formData.get('scheduled_window') || '',
        );
        if (!scheduledAt) {
          showMessage('请选择出工日期和时间窗');
          return;
        }
        try {
          await fetchJson(`/api/ops/work-orders/${workOrder.id}/redispatch`, {
            method: 'POST',
            body: JSON.stringify({
              engineer_name: formData.get('engineer_name'),
              engineer_wecom_userid: formData.get('engineer_wecom_userid') || '',
              scheduled_at: scheduledAt,
              task_content: formData.get('task_content'),
              remark: formData.get('remark') || '',
            }),
          });
          showMessage('工单已更新并重新派发');
          await refreshAll();
        } catch (error) {
          showMessage(`工单更新失败：${error.message}`);
        }
      });
    }
    const cancelFormElement = document.getElementById('cancel-form');
    if (cancelFormElement) {
      cancelFormElement.addEventListener('submit', async (event) => {
        event.preventDefault();
        const formData = new FormData(event.currentTarget);
        try {
          await fetchJson(`/api/ops/work-orders/${workOrder.id}/cancel`, {
            method: 'POST',
            body: JSON.stringify({ remark: formData.get('remark') || '' }),
          });
          showMessage('工单已取消');
          await refreshAll();
        } catch (error) {
          showMessage(`取消失败：${error.message}`);
        }
      });
    }
  }

  window.addEventListener('hashchange', () => {
    const hash = window.location.hash.replace('#', '');
    if (hash.startsWith('/work-orders/')) {
      setActiveTab('work-orders');
      const id = Number(hash.split('/').pop());
      if (id) {
        selectWorkOrder(id).catch((error) => showMessage(error.message));
      }
      return;
    }
    if (hash.includes('reviews')) {
      setActiveTab('reviews');
    }
  });

  init().catch((error) => {
    showMessage(`初始化失败：${error.message}`);
  });
})();
