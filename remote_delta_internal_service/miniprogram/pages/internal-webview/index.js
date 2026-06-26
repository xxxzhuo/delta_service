// Simple bridge page that opens an internal portal inside the mini program.
Page({
  data: {
    src: '',
  },

  onLoad(query) {
    const target = decodeURIComponent(query.target || '');
    const title = decodeURIComponent(query.title || '内部页面');
    if (!target) {
      wx.showModal({
        title: '缺少目标地址',
        content: '请返回后重新进入内部入口页。',
        showCancel: false,
      });
      return;
    }
    wx.setNavigationBarTitle({ title });
    this.setData({ src: target });
  },
});
