/*
  Dedicated engineer portal for viewing self-owned work orders only.

  Runtime config discovery walks upward from the current URL looking for a
  sibling `api` namespace, so this no-build static page can be served at
  `/engineer`, `/custom_request/engineer`, or another shared service prefix
  without rewriting the bundle.
*/
(function () {
  const PORTAL_ROLE = 'engineer';
  const TOKEN_KEY = 'repair-mvp-token-engineer';
  const USER_KEY = 'repair-mvp-user-engineer';
  const BUSINESS_TIME_ZONE = 'Asia/Shanghai';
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
    token: localStorage.getItem(TOKEN_KEY) || '',
    user: JSON.parse(localStorage.getItem(USER_KEY) || 'null'),
    runtimeConfig: null,
    workOrders: [],
    engineerSchedule: null,
    selectedWorkOrderId: null,
    pendingWorkOrderIdFromHash: null,
    scheduleDrag: null,
  };

  const WORK_ORDER_STATUS_LABELS = {
    CREATED: '已创建',
    DISPATCHED: '已派发',
    IN_PROGRESS: '处理中',
    DONE: '已完成',
    CANCELLED: '已取消',
  };

  const ROLE_LABELS = {
    engineer: '工程师',
  };

  const els = {
    runtimeHint: document.getElementById('runtime-hint'),
    currentUser: document.getElementById('current-user'),
    loginPanel: document.getElementById('login-panel'),
    engineerShell: document.getElementById('engineer-shell'),
    loginForm: document.getElementById('login-form'),
    logoutBtn: document.getElementById('logout-btn'),
    refreshAll: document.getElementById('refresh-all'),
    workOrderStatusFilter: document.getElementById('work-order-status-filter'),
    workOrderList: document.getElementById('work-order-list'),
    workOrderDetail: document.getElementById('work-order-detail'),
    engineerSchedule: document.getElementById('engineer-schedule'),
    loadEngineerSchedule: document.getElementById('load-engineer-schedule'),
    summaryTotal: document.getElementById('summary-total'),
    summaryDispatched: document.getElementById('summary-dispatched'),
    summaryInProgress: document.getElementById('summary-in-progress'),
    summaryDone: document.getElementById('summary-done'),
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
        // Restarting local/dev deployments can invalidate the signed token kept
        // in browser storage. Clear this engineer portal session and let the
        // user authenticate again with the current JWT secret.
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
      return '';
    }
    const raw = String(value).trim().replace(' ', 'T');
    const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? raw : `${raw}+08:00`;
    const date = new Date(normalized);
    return Number.isNaN(date.getTime()) ? String(value) : BUSINESS_DATETIME_FORMATTER.format(date);
  }

  function statusLabel(status) {
    return WORK_ORDER_STATUS_LABELS[status] || status || '未填写';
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
    els.engineerShell.classList.toggle('hidden', !isLoggedIn);
    els.refreshAll.classList.toggle('hidden', !isLoggedIn);
    els.logoutBtn.classList.toggle('hidden', !isLoggedIn);
  }

  function clearIdentity() {
    state.token = '';
    state.user = null;
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
    renderCurrentUser();
  }

  function persistIdentity(payload) {
    state.token = payload.access_token;
    state.user = { user_id: payload.user_id, name: payload.name, role: payload.role };
    localStorage.setItem(TOKEN_KEY, state.token);
    localStorage.setItem(USER_KEY, JSON.stringify(state.user));
    renderCurrentUser();
  }

  function renderStatusOptions(items) {
    const options = ['<option value="">全部状态</option>'];
    items.forEach((item) => options.push(`<option value="${item}">${statusLabel(item)}</option>`));
    els.workOrderStatusFilter.innerHTML = options.join('');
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
    syncSelectionFromHash();
    renderCurrentUser();
    await loadRuntimeConfig();
    maybeRedirectForExpectedRole();
    if (!state.token || !state.user || state.user.role !== 'engineer') {
      clearIdentity();
      renderLoginState(false);
      return;
    }
    renderLoginState(true);
    await refreshAll();
  }

  async function loadRuntimeConfig() {
    state.runtimeConfig = await fetchRuntimeConfig();
    els.runtimeHint.textContent = '工程师工单台已连接，仅显示当前账号名下工单';
    renderStatusOptions(state.runtimeConfig.workOrderStatuses);
  }

  function bindEvents() {
    els.loginForm.addEventListener('submit', onLoginSubmit);
    els.logoutBtn.addEventListener('click', onLogout);
    els.refreshAll.addEventListener('click', () => refreshAll().catch((error) => showMessage(error.message)));
    document.getElementById('load-work-orders').addEventListener('click', () => loadWorkOrders().catch((error) => showMessage(error.message)));
    els.loadEngineerSchedule?.addEventListener('click', () => loadEngineerSchedule().catch((error) => showMessage(error.message)));
    window.addEventListener('hashchange', () => {
      syncSelectionFromHash();
      if (state.token && state.user && state.user.role === 'engineer') {
        loadWorkOrders().catch((error) => showMessage(error.message));
      }
    });
  }

  function syncSelectionFromHash() {
    const hash = window.location.hash.replace('#', '');
    if (hash.startsWith('/work-orders/')) {
      const id = Number(hash.split('/').pop());
      state.pendingWorkOrderIdFromHash = Number.isFinite(id) ? id : null;
      return;
    }
    state.pendingWorkOrderIdFromHash = null;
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
        showMessage(`该账号包含多个身份（${data.available_roles.join('、')}），请从调度台或管理台入口登录对应身份。`);
        return;
      }
      if (data.role !== 'engineer') {
        showMessage('当前账号不是工程师身份，请前往调度台或管理台。');
        return;
      }
      persistIdentity(data);
      renderLoginState(true);
      await refreshAll();
    } catch (error) {
      showMessage(`登录失败：${error.message}`);
    }
  }

  function onLogout() {
    clearIdentity();
    renderLoginState(false);
  }

  async function refreshAll() {
    await Promise.all([loadWorkOrders(), loadEngineerSchedule()]);
  }

  async function loadEngineerSchedule() {
    if (!els.engineerSchedule) {
      return;
    }
    state.engineerSchedule = await fetchJson('/api/engineer/schedule');
    renderEngineerSchedule();
  }

  function renderEngineerSchedule() {
    const data = state.engineerSchedule;
    if (!els.engineerSchedule || !data) {
      return;
    }
    const engineer = (data.engineers || [])[0] || state.user || {};
    const dates = data.dates || [];
    const windows = data.windows || [];
    const cells = data.cells || {};
    const headerCells = dates.map((day) => {
      const parts = formatScheduleDayParts(day);
      return `<th><span class="schedule-weekday">${escapeHtml(parts.weekday)}</span><small>${escapeHtml(parts.dateLabel)}</small></th>`;
    }).join('');
    const rows = windows.map((windowName) => {
      const dateCells = dates.map((day) => {
        const cell = cells?.[engineer.userid || engineer.user_id]?.[day]?.[windowName] || { count: 0, work_orders: [] };
        const cards = cell.work_orders || [];
        const cardsHtml = cards.map((item) => {
          const pending = (item.pending_adjustments || []).length > 0;
          const priority = schedulePriority(item.status);
          const adjustable = isScheduleAdjustable(item.status);
          return `
          <button type="button" draggable="${adjustable ? 'true' : 'false'}" class="schedule-card ${scheduleStatusClass(item.status)} ${pending ? 'schedule-pending' : ''} ${adjustable ? '' : 'schedule-locked'}" data-work-order-id="${item.id}" data-work-order-status="${escapeHtml(item.status || '')}" aria-label="申请调整 ${escapeHtml(item.work_order_no)} 排班">
            <span class="schedule-card-title">${escapeHtml(item.work_order_no)}</span>
            <span class="schedule-card-text">${escapeHtml(item.customer_name || '未填写客户')}</span>
            <span class="schedule-card-text">${escapeHtml(item.location || '未填写地点')}</span>
            <span class="schedule-card-footer">
              <span class="priority-pill ${priority.className}"><i></i>${escapeHtml(priority.label)}</span>
              <span class="schedule-card-engineer">${escapeHtml(statusLabel(item.status))}</span>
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
            <h2><span class="schedule-title-icon" aria-hidden="true"></span>个人排班表</h2>
            <p>上午 / 下午 / 晚上拖拽申请调整 · ${escapeHtml(data.date_from)} 至 ${escapeHtml(data.date_to)} · ${escapeHtml(engineer.name || state.user?.name || '')}</p>
          </div>
          <div class="schedule-legend">
            <span><i class="legend-dot priority-high"></i>高优先级</span>
            <span><i class="legend-dot priority-medium"></i>中优先级</span>
            <span><i class="legend-dot priority-low"></i>低优先级</span>
          </div>
        </div>
        <div class="schedule-scroll">
          <table class="schedule-table timetable">
            <thead>
              <tr><th><span>时段 /</span><span>星期</span></th>${headerCells}</tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>
    `;
    els.engineerSchedule.querySelectorAll('[data-work-order-id]').forEach((button) => {
      button.addEventListener('click', async () => {
        await selectWorkOrder(Number(button.dataset.workOrderId));
      });
      button.addEventListener('dragstart', (event) => {
        if (!isScheduleAdjustable(button.dataset.workOrderStatus)) {
          event.preventDefault();
          showMessage('\u5df2\u5b8c\u6210\u6216\u5df2\u53d6\u6d88\u7684\u5de5\u5355\u4e0d\u80fd\u8c03\u6574\u6392\u73ed');
          return;
        }
        state.scheduleDrag = { workOrderId: Number(button.dataset.workOrderId) };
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
        await submitEngineerScheduleRequest(cell.dataset.scheduleDate, cell.dataset.scheduleWindow);
      });
    });
  }

  function isScheduleAdjustable(status) {
    return !['DONE', 'CANCELLED'].includes(String(status || '').toUpperCase());
  }

  async function submitEngineerScheduleRequest(scheduledDate, scheduleWindow) {
    const drag = state.scheduleDrag;
    if (!drag || !scheduledDate || !scheduleWindow) {
      return;
    }
    const reason = await openEngineerScheduleReason(drag, scheduledDate, scheduleWindow);
    if (!reason) {
      return;
    }
    await fetchJson('/api/engineer/schedule/adjustment-requests', {
      method: 'POST',
      body: JSON.stringify({
        work_order_id: drag.workOrderId,
        scheduled_date: scheduledDate,
        schedule_window: scheduleWindow,
        reason,
      }),
    });
    showMessage('调整申请已提交，等待管理台确认');
    await loadEngineerSchedule();
  }

  function openEngineerScheduleReason(drag, scheduledDate, scheduleWindow) {
    return new Promise((resolve) => {
      const overlay = document.createElement('div');
      overlay.className = 'schedule-adjust-overlay';
      overlay.innerHTML = `
        <div class="schedule-adjust-dialog" role="dialog" aria-modal="true" aria-labelledby="schedule-adjust-title">
          <div class="schedule-adjust-header">
            <h3 id="schedule-adjust-title">申请调整排班</h3>
            <button type="button" class="secondary-btn" data-schedule-cancel>关闭</button>
          </div>
          <form class="schedule-adjust-form">
            <div class="schedule-adjust-summary">
              <strong>工单 #${escapeHtml(drag.workOrderId)}</strong>
              <span>申请调整到 ${escapeHtml(formatScheduleDay(scheduledDate))} ${escapeHtml(scheduleWindow)}</span>
            </div>
            <label>
              调整原因
              <textarea name="reason" required placeholder="请填写需要调整的原因"></textarea>
            </label>
            <div class="inline-actions schedule-adjust-actions">
              <button type="submit">提交申请</button>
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
          close('');
        }
      });
      overlay.querySelector('form').addEventListener('submit', (event) => {
        event.preventDefault();
        const reason = String(new FormData(event.currentTarget).get('reason') || '').trim();
        if (!reason) {
          showMessage('调整原因必填');
          return;
        }
        close(reason);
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

  async function loadWorkOrders() {
    const params = new URLSearchParams();
    const status = els.workOrderStatusFilter.value;
    if (status) params.set('status', status);
    state.workOrders = await fetchJson(`/api/engineer/work-orders?${params.toString()}`);
    renderSummary();
    renderWorkOrderList();
    if (state.workOrders.length > 0) {
      const firstId = state.pendingWorkOrderIdFromHash && state.workOrders.find((item) => item.id === state.pendingWorkOrderIdFromHash)
        ? state.pendingWorkOrderIdFromHash
        : state.selectedWorkOrderId && state.workOrders.find((item) => item.id === state.selectedWorkOrderId)
          ? state.selectedWorkOrderId
          : state.workOrders[0].id;
      await selectWorkOrder(firstId);
    } else {
      state.selectedWorkOrderId = null;
      els.workOrderDetail.innerHTML = '当前没有工单';
    }
  }

  function renderSummary() {
    els.summaryTotal.textContent = state.workOrders.length;
    els.summaryDispatched.textContent = state.workOrders.filter((item) => item.status === 'DISPATCHED').length;
    els.summaryInProgress.textContent = state.workOrders.filter((item) => item.status === 'IN_PROGRESS').length;
    els.summaryDone.textContent = state.workOrders.filter((item) => item.status === 'DONE').length;
  }

  function renderWorkOrderList() {
    els.workOrderList.innerHTML = state.workOrders.map((item) => `
      <button class="list-item ${item.id === state.selectedWorkOrderId ? 'active' : ''}" data-work-order-id="${item.id}">
        <h3>${item.work_order_no}</h3>
        <div class="meta">时间：${item.scheduled_at}</div>
        <div class="meta">任务：${item.task_content}</div>
        <div><span class="tag">${statusLabel(item.status)}</span><span class="helper">派发次数：${item.dispatch_count}</span></div>
      </button>
    `).join('') || '<div class="empty-state">当前没有工单</div>';
    els.workOrderList.querySelectorAll('[data-work-order-id]').forEach((button) => {
      button.addEventListener('click', async () => {
        await selectWorkOrder(Number(button.dataset.workOrderId));
      });
    });
  }

  async function selectWorkOrder(workOrderId) {
    state.selectedWorkOrderId = workOrderId;
    window.location.hash = `#/work-orders/${workOrderId}`;
    renderWorkOrderList();
    const detail = await fetchJson(`/api/engineer/work-orders/${workOrderId}`);
    renderWorkOrderDetail(detail);
  }

  function renderWorkOrderDetail(detail) {
    const workOrder = detail.work_order;
    const request = detail.request;
    const events = detail.events || [];
    const actionBlock = workOrder.status === 'CANCELLED'
      ? '<p class="helper">该工单已取消，无法继续更新。</p>'
      : workOrder.status === 'DONE'
        ? '<p class="helper">该工单已完成，如需变更请联系管理员。</p>'
        : `
          <h3>执行反馈</h3>
          <form id="progress-form" class="custom-plan-form">
            <label>
              工单状态
              <select name="status">
                <option value="IN_PROGRESS" ${workOrder.status === 'IN_PROGRESS' ? 'selected' : ''}>处理中</option>
                <option value="DONE">已完成</option>
              </select>
            </label>
            <label style="grid-column: 1 / -1;">
              现场备注
              <textarea name="remark" placeholder="例如：已更换损坏部件，等待客户确认">${workOrder.latest_remark || ''}</textarea>
            </label>
            <div class="inline-actions">
              <button type="submit">提交状态更新</button>
            </div>
          </form>
        `;
    els.workOrderDetail.innerHTML = `
      <div class="detail">
        <h3>工单详情</h3>
        <p><span class="tag">${statusLabel(workOrder.status)}</span>${workOrder.work_order_no}</p>
        <p>工程师：${workOrder.engineer_name}</p>
        <p>工程师账号：${workOrder.engineer_wecom_userid}</p>
        <p>时间：${workOrder.scheduled_at}</p>
        <p>任务：${workOrder.task_content}</p>
        ${request ? `<h3>来源请求</h3><p>${request.request_no} | ${request.location} | ${request.problem_type}</p>` : ''}
        ${actionBlock}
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

    const progressForm = document.getElementById('progress-form');
    if (progressForm) {
      progressForm.addEventListener('submit', async (event) => {
        event.preventDefault();
        const formData = new FormData(event.currentTarget);
        try {
          await fetchJson(`/api/engineer/work-orders/${workOrder.id}/progress`, {
            method: 'POST',
            body: JSON.stringify({
              status: formData.get('status'),
              remark: formData.get('remark') || '',
            }),
          });
          showMessage('工单状态已更新');
          await refreshAll();
        } catch (error) {
          showMessage(`更新失败：${error.message}`);
        }
      });
    }
  }

  init().catch((error) => {
    showMessage(`初始化失败：${error.message}`);
  });
})();
