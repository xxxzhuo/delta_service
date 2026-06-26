/**
 * Shared HTTP helpers for the browser customer portal.
 * 与微信小程序共用同一套接口契约（方案 B）。
 *
 * 页面保持为无需构建的静态 HTML，因此不能在编译期写入接口基础路径。
 * 运行时配置会从当前门户地址向上查找同级 `api` 命名空间（例如
 * `/custom_request/customer/` -> `/custom_request/api/`) and then falls back to
 * the historical root `/api/` path for local/default deployments.
 */
(function (global) {
  let runtimeConfigPromise = null;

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

  async function loadRuntimeConfig() {
    if (!runtimeConfigPromise) {
      runtimeConfigPromise = fetchRuntimeConfig();
    }
    return runtimeConfigPromise;
  }

  function formatBackendError(detail) {
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] || {};
      const location = Array.isArray(first.loc) ? first.loc.slice(1).join(' / ') : '';
      return location ? `${location}：${first.msg || '请求参数不合法'}` : first.msg || '请求参数不合法';
    }
    if (typeof detail === 'string' && detail.trim()) {
      return detail;
    }
    return '请求失败';
  }

  async function apiRequest(path, options = {}) {
    const config = await loadRuntimeConfig();
    const url = `${config.apiBaseUrl.replace(/\/$/, '')}${path}`;
    const headers = { ...(options.headers || {}) };
    if (options.body && !(options.body instanceof FormData)) {
      headers['Content-Type'] = 'application/json';
    }
    const response = await fetch(url, { ...options, headers });
    if (!response.ok) {
      let detail = null;
      try {
        detail = await response.json();
      } catch (error) {
        detail = null;
      }
      throw new Error(formatBackendError(detail?.detail));
    }
    if (response.status === 204) {
      return null;
    }
    return response.json();
  }

  async function uploadAttachment(file) {
    const formData = new FormData();
    formData.append('file', file);
    return apiRequest('/mini/attachments', { method: 'POST', body: formData });
  }

  async function createRepairRequest(payload) {
    return apiRequest('/mini/requests', { method: 'POST', body: JSON.stringify(payload) });
  }

  async function listRepairRequests(phone) {
    const query = encodeURIComponent(phone);
    return apiRequest(`/mini/requests?phone=${query}`);
  }

  async function getRepairRequestDetail(requestId) {
    return apiRequest(`/mini/requests/${requestId}`);
  }

  async function lookupVehicle(plate) {
    return apiRequest(`/public/vehicles/lookup?plate=${encodeURIComponent(plate)}`);
  }

  global.CustomerApi = {
    loadRuntimeConfig,
    uploadAttachment,
    createRepairRequest,
    listRepairRequests,
    getRepairRequestDetail,
    lookupVehicle,
  };
})(window);
