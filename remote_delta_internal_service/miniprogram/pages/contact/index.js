// Minimal customer-support page for request follow-up.
// The MVP does not integrate a live-chat system yet, so this page explains what
// information the customer should provide when contacting support.
Page({
  data: {
    requestNo: '',
    phone: '',
    statusText: '待处理',
  },

  onLoad(query) {
    this.setData({
      requestNo: decodeURIComponent(query.requestNo || ''),
      phone: decodeURIComponent(query.phone || ''),
      statusText: decodeURIComponent(query.statusText || '待处理'),
    });
  },

  copyRequestNo() {
    if (!this.data.requestNo) {
      wx.showToast({ title: '当前没有可复制的请求编号', icon: 'none' });
      return;
    }
    wx.setClipboardData({
      data: this.data.requestNo,
      success: () => {
        wx.showToast({ title: '请求编号已复制', icon: 'success' });
      },
    });
  },
});
