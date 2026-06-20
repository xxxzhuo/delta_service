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

  function formatDateTime(value) {
    if (!value) {
      return '未填写';
    }
    const normalized = String(value).trim().replace(' ', 'T');
    const date = new Date(normalized);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
  }

  function renderKeyValueItem(label, value) {
    return `
      <div class="detail-item">
        <strong>${escapeHtml(label)}</strong>
        <div>${escapeHtml(value || '未填写')}</div>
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

  function renderProcessingViewSection(processingView, processingResult) {
    if (!processingView) {
      return '<div class="helper">暂无处理器结果</div>';
    }
    const sections = (processingView.sections || []).map((section) => {
      const itemsHtml = section.type === 'material_match_review'
        ? (section.items || []).map(renderMaterialMatchReviewItem).join('')
        : (section.items || []).map((item) => {
          if ('label' in item || 'value' in item) {
            return `<div class="meta">${escapeHtml(item.label || '')}：${escapeHtml(item.value || '未填写')}</div>`;
          }
          return `<div class="meta">${Object.entries(item).map(([key, value]) => `${escapeHtml(key)}：${escapeHtml(value)}`).join(' | ')}</div>`;
        }).join('');
      return `
        <div class="event-card">
          <strong>${escapeHtml(section.title || section.type || '处理信息')}</strong>
          ${itemsHtml || '<div class="helper">暂无明细</div>'}
        </div>
      `;
    }).join('');
    const actions = (processingView.actions || []).map((action) => `
      <button type="button" class="secondary" data-processing-action="${escapeHtml(action.code)}">${escapeHtml(action.label || action.code)}</button>
    `).join('');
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
      ${rawJson}
    `;
  }

  function bindProcessingActions(container, requestId) {
    container.querySelectorAll('[data-processing-action]').forEach((button) => {
      button.addEventListener('click', async () => {
        const action = button.dataset.processingAction;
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
    return (state.runtimeConfig?.internalUsers || []).filter((item) => {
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

  function buildHourlyWindowOptions(selectedWindow = '') {
    const options = ['<option value="">请选择时间窗</option>'];
    for (let hour = 0; hour < 24; hour += 1) {
      const start = String(hour).padStart(2, '0');
      const end = String((hour + 1) % 24).padStart(2, '0');
      const value = `${start}:00-${end}:00`;
      const selected = value === selectedWindow ? 'selected' : '';
      options.push(`<option value="${value}" ${selected}>${value}</option>`);
    }
    return options.join('');
  }

  function parseScheduledSlot(rawValue = '') {
    const trimmed = String(rawValue || '').trim();
    const match = trimmed.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2})/);
    if (!match) {
      return { date: '', window: '' };
    }
    const hour = Number(match[2]);
    if (Number.isNaN(hour) || hour < 0 || hour > 23) {
      return { date: match[1], window: '' };
    }
    const start = String(hour).padStart(2, '0');
    const end = String((hour + 1) % 24).padStart(2, '0');
    return {
      date: match[1],
      window: `${start}:00-${end}:00`,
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

  function bindEvents() {
    document.querySelectorAll('.tab').forEach((button) => {
      button.addEventListener('click', () => setActiveTab(button.dataset.tab));
    });
    els.loginForm.addEventListener('submit', onLoginSubmit);
    els.logoutBtn.addEventListener('click', onLogout);
    els.refreshAll.addEventListener('click', () => refreshAll().catch((error) => showMessage(error.message)));
    document.getElementById('load-reviews').addEventListener('click', () => loadReviews().catch((error) => showMessage(error.message)));
    document.getElementById('load-requests').addEventListener('click', () => loadRequests().catch((error) => showMessage(error.message)));
    document.getElementById('load-work-orders').addEventListener('click', () => loadWorkOrders().catch((error) => showMessage(error.message)));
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
    await Promise.all([loadSummary(), loadReviews(), loadRequests(), loadWorkOrders()]);
  }

  async function loadSummary() {
    const data = await fetchJson('/api/ops/dashboard/summary');
    Object.entries(summaryIds).forEach(([key, element]) => {
      element.textContent = data[key] || 0;
    });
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
        <div class="meta">工程师：${plan.content.engineer_name} | 时间：${plan.content.scheduled_at}</div>
        <div class="meta">任务：${plan.content.task_content}</div>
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
            <label><input type="radio" name="decision-mode" value="DIRECT" checked /> 直接采用选中方案</label>
            <label><input type="radio" name="decision-mode" value="CUSTOM" /> 基于选中方案修改</label>
          </div>
          <div id="custom-plan-fields" class="custom-plan-form hidden">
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
                ${buildHourlyWindowOptions(defaultSchedule.window)}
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
        <div>${new Date(item.created_at).toLocaleString()}</div>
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
        </div>
      `).join('')
      : '<div class="helper">暂无审核记录</div>';
    const plansSection = plans.length
      ? plans.map((plan) => `
        <div class="event-card">
          <strong>${escapeHtml(plan.title)} <span class="tag">方案${escapeHtml(plan.plan_code)}</span></strong>
          <div class="meta">${escapeHtml(plan.summary || '无摘要')}</div>
          <div class="meta">工程师：${escapeHtml(plan.content?.engineer_name || '未填写')} | 时间：${escapeHtml(plan.content?.scheduled_at || '未填写')}</div>
          <div class="meta">任务：${escapeHtml(plan.content?.task_content || '未填写')}</div>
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
          ${renderKeyValueItem('车牌号', request.vehicle_plate || '未填写')}
          ${renderKeyValueItem('车辆是否停运', request.service_suspension ? '是' : '否')}
          ${renderKeyValueItem('问题类型', request.problem_type)}
          ${renderKeyValueItem('位置', request.location)}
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
          <label>出工时间<input type="text" name="scheduled_at" value="${workOrder.scheduled_at}" /></label>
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
            <div class="meta">${event.operator_name} | ${new Date(event.created_at).toLocaleString()}</div>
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
        try {
          await fetchJson(`/api/ops/work-orders/${workOrder.id}/redispatch`, {
            method: 'POST',
            body: JSON.stringify({
              engineer_name: formData.get('engineer_name'),
              engineer_wecom_userid: formData.get('engineer_wecom_userid') || '',
              scheduled_at: formData.get('scheduled_at'),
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
