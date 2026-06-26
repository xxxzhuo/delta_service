// Success page after a customer submits a repair request.
Page({
  data: {
    requestNo: '',
  },

  onLoad(query) {
    this.setData({
      requestNo: query.requestNo || getApp().globalData.lastRequestNo || '',
    });
  },

  goToMyRequests() {
    wx.navigateTo({ url: '/pages/my-requests/index' });
  },

  backToSubmit() {
    wx.navigateBack({ delta: 1 });
  },
});
