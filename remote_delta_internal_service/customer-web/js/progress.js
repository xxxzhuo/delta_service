/**
 * 浏览器客户入口共用的请求状态展示映射。
 *
 * 后端会返回由真实 Delta 处理结果生成的客户进度对象。若旧详情数据里没有该对象，
 * 这里会回退到历史工单状态映射，保持页面兼容。
 */
(function (global) {
  function normalizeCustomerProgress(progress) {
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
  }

  function toCustomerRequestStatus(workOrderStatus) {
    if (workOrderStatus === 'DONE') {
      return '已完成';
    }
    if (workOrderStatus === 'DISPATCHED' || workOrderStatus === 'IN_PROGRESS') {
      return '已经派发工单';
    }
    return '待处理';
  }

  function buildRequestProgress(selectedRequest) {
    const backendProgress = normalizeCustomerProgress(selectedRequest?.customer_progress);
    if (backendProgress) {
      return backendProgress;
    }

    const workOrder = selectedRequest?.work_orders?.[0] || null;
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
        statusText: toCustomerRequestStatus(workOrderStatus),
        engineerName: '',
        scheduledAt: '',
        completedAt: workOrder.updated_at || '',
        contactButtonText: '有疑问？联系客服',
        showContactButton: true,
      };
    }
    return {
      statusText: toCustomerRequestStatus(workOrderStatus),
      engineerName: workOrder.engineer_name || '',
      scheduledAt: workOrder.scheduled_at || '',
      completedAt: '',
      contactButtonText: '',
      showContactButton: false,
    };
  }

  global.CustomerProgress = { buildRequestProgress };
})(window);
