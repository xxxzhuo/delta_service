// Customer request-tracking page for the mini program.
// The customer only sees the request lifecycle in this MVP. Internal concepts
// such as candidate plans and separate work-order pages stay hidden so the UI
// matches the simplified product language used with customers. When the backend
// returns the Delta-aware `customer_progress` DTO, this page uses it as the
// source of truth and keeps the older local mapping as a compatibility fallback.
const api = require('../../services/api.js');

Page({
  data: {
    phone: '',
    requests: [],
    loaded: false,
    selectedRequest: null,
  },

  _normalizeCustomerProgress(progress) {
    if (!progress) {
      return null;
    }
    return {
      statusText: progress.statusText || progress.status_text || '待处理',
      engineerName: progress.engineerName || progress.engineer_name || '',
      scheduledAt: progress.scheduledAt || progress.scheduled_at || '',
      completedAt: progress.completedAt || progress.completed_at || '',
      contactButtonText: progress.contactButtonText || progress.contact_button_text || '联系客服',
      showContactButton: Boolean(progress.showContactButton ?? progress.show_contact_button),
    };
  },

  _toCustomerRequestStatus(workOrderStatus) {
    if (workOrderStatus === 'DONE') {
      return '已完成';
    }
    if (workOrderStatus === 'DISPATCHED' || workOrderStatus === 'IN_PROGRESS') {
      return '已经派发工单';
    }
    return '待处理';
  },

  _buildRequestProgress(selectedRequest) {
    const backendProgress = this._normalizeCustomerProgress(selectedRequest?.customer_progress);
    if (backendProgress) {
      return backendProgress;
    }

    const workOrder = selectedRequest?.work_orders?.[0] || null;
    // Cancelled work orders are treated as "待处理" on the customer page so we
    // do not expose internal dispatch exceptions. Customers only see whether a
    // request is waiting, has an assigned visit, or is finished.
    const workOrderStatus = workOrder?.status || '';
    const requestStatus = selectedRequest?.request?.status || '';
    if (!workOrder || workOrderStatus === 'CANCELLED') {
      if (requestStatus === 'WAITING_SPARE') {
        return {
          statusText: '备件准备中',
          engineerName: '',
          scheduledAt: '',
          completedAt: '',
          contactButtonText: '联系客服',
          showContactButton: true,
        };
      }
      return {
        statusText: '待处理',
        engineerName: '',
        scheduledAt: '',
        completedAt: '',
        contactButtonText: '联系客服',
        showContactButton: true,
      };
    }
    if (workOrderStatus === 'DONE') {
      return {
        statusText: this._toCustomerRequestStatus(workOrderStatus),
        engineerName: '',
        scheduledAt: '',
        completedAt: workOrder.updated_at || '',
        contactButtonText: '有疑问？联系客服',
        showContactButton: true,
      };
    }
    return {
      statusText: this._toCustomerRequestStatus(workOrderStatus),
      engineerName: workOrder.engineer_name || '',
      scheduledAt: workOrder.scheduled_at || '',
      completedAt: '',
      contactButtonText: '',
      showContactButton: false,
    };
  },

  onLoad() {
    const app = getApp();
    if (app.globalData.lastPhone) {
      this.setData({ phone: app.globalData.lastPhone });
    }
  },

  onPhoneInput(event) {
    this.setData({ phone: event.detail.value });
  },

  async loadRequests() {
    if (!this.data.phone) {
      wx.showToast({ title: '请输入手机号', icon: 'none' });
      return;
    }
    try {
      const requests = await api.listRepairRequests(this.data.phone);
      this.setData({ requests, loaded: true, selectedRequest: null });
      if (requests.length > 0) {
        await this.loadRequestDetail(requests[0].id);
      }
    } catch (error) {
      wx.showToast({ title: error.message || '查询失败', icon: 'none' });
    }
  },

  async selectRequest(event) {
    const requestId = event.currentTarget.dataset.requestId;
    await this.loadRequestDetail(requestId);
  },

  async loadRequestDetail(requestId) {
    try {
      const selectedRequest = await api.getRepairRequestDetail(requestId);
      this.setData({
        selectedRequest: {
          ...selectedRequest,
          progress: this._buildRequestProgress(selectedRequest),
        },
      });
    } catch (error) {
      wx.showToast({ title: error.message || '详情加载失败', icon: 'none' });
    }
  },

  goToContact() {
    const selectedRequest = this.data.selectedRequest;
    const query = [
      `requestNo=${encodeURIComponent(selectedRequest?.request?.request_no || '')}`,
      `phone=${encodeURIComponent(this.data.phone || '')}`,
      `statusText=${encodeURIComponent(selectedRequest?.progress?.statusText || '待处理')}`,
    ].join('&');
    wx.navigateTo({ url: `/pages/contact/index?${query}` });
  },
});
