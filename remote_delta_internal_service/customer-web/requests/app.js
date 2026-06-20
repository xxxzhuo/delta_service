/**
 * 浏览器版请求查询，和小程序“我的请求”保持一致。
 */
(function () {
  const state = {
    phone: sessionStorage.getItem('repair-mvp-last-phone') || '',
    requests: [],
    selectedId: null,
  };

  const els = {
    phone: document.getElementById('phone'),
    loadBtn: document.getElementById('load-btn'),
    resultsPanel: document.getElementById('results-panel'),
    requestList: document.getElementById('request-list'),
    requestDetail: document.getElementById('request-detail'),
  };

  const REQUEST_STATUS_LABELS = {
    SUBMITTED: '已提交',
    PROCESSING: '分析中',
    PENDING_REVIEW: '待调度审核',
    WAITING_SPARE: '备件待确认',
    COMPLETED: '已完成',
    FAILED: '处理失败',
  };

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function statusLabel(status) {
    return REQUEST_STATUS_LABELS[status] || status || '未填写';
  }

  function renderDetail(detail) {
    const progress = CustomerProgress.buildRequestProgress(detail);
    const request = detail.request;
    let body = `
      <p><strong>状态：</strong>${escapeHtml(progress.statusText)}</p>
      <p><strong>请求编号：</strong>${escapeHtml(request.request_no)}</p>
      <p><strong>问题类型：</strong>${escapeHtml(request.problem_type)}</p>
    `;
    if (progress.engineerName) {
      body += `<p><strong>维修工程师：</strong>${escapeHtml(progress.engineerName)}</p>`;
      body += `<p><strong>预期时间：</strong>${escapeHtml(progress.scheduledAt || '未填写')}</p>`;
    }
    if (progress.completedAt) {
      body += `<p><strong>完成时间：</strong>${escapeHtml(progress.completedAt)}</p>`;
    }
    if (progress.showContactButton) {
      const query = new URLSearchParams({
        requestNo: request.request_no,
        phone: state.phone,
        statusText: progress.statusText,
      });
      body += `<p><a class="btn secondary" href="../contact/?${query.toString()}">${escapeHtml(progress.contactButtonText)}</a></p>`;
    }
    els.requestDetail.innerHTML = body;
    els.requestDetail.classList.remove('hidden');
  }

  async function loadDetail(requestId) {
    const detail = await CustomerApi.getRepairRequestDetail(requestId);
    state.selectedId = requestId;
    renderDetail(detail);
    els.requestList.querySelectorAll('li').forEach((item) => {
      item.classList.toggle('active', Number(item.dataset.requestId) === requestId);
    });
  }

  function renderList(requests) {
    els.requestList.innerHTML = requests
      .map(
        (item) => `
        <li data-request-id="${item.id}">
          <div><strong>${escapeHtml(item.request_no)}</strong> · ${escapeHtml(item.problem_type)}</div>
          <div class="helper">${escapeHtml(statusLabel(item.status))} · ${escapeHtml(item.created_at)}</div>
        </li>`,
      )
      .join('');
    els.requestList.querySelectorAll('li').forEach((item) => {
      item.addEventListener('click', () => loadDetail(Number(item.dataset.requestId)).catch((error) => window.alert(error.message)));
    });
  }

  async function loadRequests() {
    const phone = els.phone.value.trim();
    if (!phone) {
      window.alert('请输入手机号');
      return;
    }
    state.phone = phone;
    sessionStorage.setItem('repair-mvp-last-phone', phone);
    const requests = await CustomerApi.listRepairRequests(phone);
    state.requests = requests;
    els.resultsPanel.classList.remove('hidden');
    renderList(requests);
    if (requests.length > 0) {
      await loadDetail(requests[0].id);
    } else {
      els.requestDetail.classList.add('hidden');
      els.requestDetail.innerHTML = '<p class="helper">暂无请求记录。</p>';
      els.requestDetail.classList.remove('hidden');
    }
  }

  function init() {
    const params = new URLSearchParams(window.location.search);
    if (params.get('phone')) {
      state.phone = params.get('phone');
    }
    els.phone.value = state.phone;
    els.loadBtn.addEventListener('click', () => loadRequests().catch((error) => window.alert(error.message)));
    if (state.phone) {
      loadRequests().catch(() => {});
    }
  }

  init();
})();
