// Shared API helpers for the mini program MVP.
// The helpers wrap request handling so page code stays focused on the form flow.
const runtimeConfig = require('../utils/runtime-config.js');

function ensureRuntimeConfig() {
  // The generated file is machine-specific because it depends on app-config.yaml.
  if (!runtimeConfig || !runtimeConfig.apiBaseUrl || runtimeConfig.apiBaseUrl === '__RENDER_REQUIRED__') {
    throw new Error('缺少小程序运行时配置，请先执行 `bash deploy/render.sh` 或 `bash deploy/start.sh`。');
  }
}

function formatBackendError(detail) {
  if (Array.isArray(detail) && detail.length > 0) {
    const firstItem = detail[0] || {};
    const location = Array.isArray(firstItem.loc) ? firstItem.loc.slice(1).join(' / ') : '';
    return location ? `${location}：${firstItem.msg || '请求参数不合法'}` : (firstItem.msg || '请求参数不合法');
  }
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  return '请求失败';
}

function request({ url, method = 'GET', data = {} }) {
  ensureRuntimeConfig();
  return new Promise((resolve, reject) => {
    wx.request({
      url: `${runtimeConfig.apiBaseUrl}${url}`,
      method,
      data,
      success(res) {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          resolve(res.data);
        } else {
          reject(new Error(formatBackendError(res.data?.detail)));
        }
      },
      fail(err) {
        reject(err);
      },
    });
  });
}

function uploadAttachment(filePath) {
  ensureRuntimeConfig();
  return new Promise((resolve, reject) => {
    wx.uploadFile({
      url: `${runtimeConfig.apiBaseUrl}/mini/attachments`,
      filePath,
      name: 'file',
      formData: {},
      success(res) {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          try {
            resolve(JSON.parse(res.data));
          } catch (error) {
            reject(error);
          }
        } else {
          try {
            const payload = JSON.parse(res.data);
            reject(new Error(payload?.detail || '上传失败'));
          } catch (error) {
            reject(new Error('上传失败'));
          }
        }
      },
      fail(err) {
        reject(err);
      },
    });
  });
}

function createRepairRequest(payload) {
  return request({ url: '/mini/requests', method: 'POST', data: payload });
}

function listRepairRequests(phone) {
  const query = phone ? `?phone=${encodeURIComponent(phone)}` : '';
  return request({ url: `/mini/requests${query}` });
}

function getRepairRequestDetail(requestId) {
  return request({ url: `/mini/requests/${requestId}` });
}

function listWorkOrders(phone) {
  return request({ url: `/mini/work-orders?phone=${encodeURIComponent(phone)}` });
}

function getWorkOrderDetail(workOrderId) {
  return request({ url: `/mini/work-orders/${workOrderId}` });
}

module.exports = {
  uploadAttachment,
  createRepairRequest,
  listRepairRequests,
  getRepairRequestDetail,
  listWorkOrders,
  getWorkOrderDetail,
};
